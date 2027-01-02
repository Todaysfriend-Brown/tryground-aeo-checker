"""AEO 체커 자동 검증 (API 호출 없음).

실행:  python -m unittest discover -s tests -v

주간 실행(GitHub Actions) 전에 자동으로 돌아서, 브랜드 감지·에러/잘림 판별·집계·재시도 로직이 깨졌거나
저장된 history.json이 어긋나 있으면 API 비용을 쓰기 전에 실행을 멈춘다.
"""
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import aeo_checker as ac  # noqa: E402

GOOD = "1. 위워크 - 위치: 홍대 | URL: https://wework.com\n" + "상세 설명입니다. " * 30
BRAND = "1. **트라이그라운드 낙성대점** - 위치: 낙성대 | URL: https://tryground.co.kr\n" + "상세 설명입니다. " * 30
TRUNCATED = "영등포 지역에서 소호사무실을 찾으시는군요! 웹 검색을 통해 현재 운영 중인"   # 실제 Gemini 잘림 응답과 같은 형태(41자)


class ApiError(Exception):
    """OpenAI/Anthropic 스타일(.status_code) 또는 google-genai 스타일(.code) 예외 흉내"""
    def __init__(self, status, text=""):
        super().__init__(text or f"error {status}")
        self.status_code = status
        self.code = status


def entry_for(date, engine, results, settings=None):
    e = {"date": date, "engine": engine, **ac.stats_fields(ac.calc_stats(results)), "detail": results}
    if settings is not None:
        e["settings"] = settings
    return e


def all_results(raw):
    return {p["id"]: ac.parse_result(raw) for p in ac.PROMPTS}


class BrandDetection(unittest.TestCase):
    def test_full_name_and_english_case_insensitive(self):
        self.assertTrue(ac.has_brand("1. 트라이그라운드 낙성대점"))
        self.assertTrue(ac.has_brand("TRYGROUND 홍대점"))
        self.assertTrue(ac.has_brand("visit tryground.co.kr"))

    def test_short_alias_as_own_word(self):
        self.assertTrue(ac.has_brand("트그 홍대점을 추천합니다"))
        self.assertTrue(ac.has_brand("트그는 합정역 근처입니다"))   # 조사가 붙어도 인정

    def test_short_alias_inside_other_word_is_not_a_hit(self):
        self.assertFalse(ac.has_brand("1. 퍼스트그룹 공유오피스"))
        self.assertFalse(ac.has_brand("웨스트그룹 강남점"))

    def test_no_brand(self):
        self.assertFalse(ac.has_brand(GOOD))

    def test_citation_type(self):
        self.assertEqual(ac.parse_result(BRAND)["citationType"], "홈페이지 링크")
        text_only = "1. 트라이그라운드 - 위치: 낙성대\n" + "상세 설명입니다. " * 30
        self.assertEqual(ac.parse_result(text_only)["citationType"], "텍스트만 언급")
        self.assertEqual(ac.parse_result(GOOD)["citationType"], "미언급")


class ErrorClassification(unittest.TestCase):
    def test_real_world_error_texts_are_invalid(self):
        samples = [
            "Error code: 404 - {'error': {'message': 'The model `gpt-4o-mini-search-preview` has been deprecated'}}",
            "Error code: 400 - {'type': 'error', 'error': {'message': 'Your credit balance is too low'}}",
            "404 NOT_FOUND. {'error': {'message': 'models/gemini-3-flash is not found'}}",
            "429 RESOURCE_EXHAUSTED. {'error': {'message': 'You exceeded your current quota'}}",
        ]
        for raw in samples:
            self.assertTrue(ac.is_error_result({"raw": raw, "mentioned": False}), raw[:40])

    def test_truncated_and_empty_are_invalid(self):
        self.assertTrue(ac.is_error_result({"raw": TRUNCATED}))
        self.assertTrue(ac.is_error_result({"raw": ""}))
        self.assertTrue(ac.is_error_result({}))

    def test_normal_answers_are_valid(self):
        self.assertFalse(ac.is_error_result({"raw": GOOD}))
        self.assertFalse(ac.is_error_result({"raw": BRAND}))

    def test_explicit_error_flag(self):
        self.assertTrue(ac.is_error_result({"raw": GOOD, "error": True}))


class Stats(unittest.TestCase):
    def test_errors_are_excluded_from_denominator(self):
        results = all_results(GOOD)
        results["p1"] = ac.parse_result(BRAND)                        # 언급 1건
        for pid in ("p2", "p3", "p4", "p5"):
            results[pid] = {"mentioned": False, "raw": "429 RESOURCE_EXHAUSTED. quota", "error": True}
        s = ac.calc_stats(results)
        self.assertEqual((s["total"], s["errors"], s["mentioned"]), (6, 4, 1))
        self.assertAlmostEqual(s["mention_rate"], 1 / 6 * 100)

    def test_too_few_valid_responses_excludes_the_whole_run(self):
        results = {p["id"]: {"mentioned": False, "raw": "Error code: 400 - x", "error": True} for p in ac.PROMPTS}
        results["p1"] = ac.parse_result(BRAND)     # 10개 중 1개만 유효 → 1/1=100% 같은 왜곡 방지
        s = ac.calc_stats(results)
        self.assertEqual(s["total"], 0)
        self.assertEqual(s["errors"], 9)

    def test_all_valid(self):
        s = ac.calc_stats(all_results(GOOD))
        self.assertEqual((s["total"], s["errors"], s["mention_rate"]), (10, 0, 0))


class RetryAndPacing(unittest.TestCase):
    def run_engine(self, fn, engine="Claude", prompts=2):
        calls = {"n": 0}

        def wrapped(question):
            calls["n"] += 1
            return fn(calls["n"])

        sleeps = []
        with mock.patch.object(ac.time, "sleep", side_effect=lambda s: sleeps.append(round(s))), \
                mock.patch.dict(ac.CALL_FN, {engine: wrapped}), \
                mock.patch.object(ac, "PROMPTS", ac.PROMPTS[:prompts]), \
                contextlib.redirect_stdout(io.StringIO()):
            results = ac.run_engine(engine)
        return results, calls["n"], sleeps

    def test_429_waits_for_retry_delay_then_succeeds(self):
        class Quota(ApiError):
            def __str__(self):
                return "429 RESOURCE_EXHAUSTED. {'retryDelay': '47s'}"

        def fn(n):
            if n == 1:
                raise Quota(429)
            return GOOD

        results, calls, sleeps = self.run_engine(fn)
        self.assertEqual(sleeps, [49])                      # 47초 + 여유 2초
        self.assertFalse(results["p1"].get("error"))

    def test_non_transient_errors_are_not_retried(self):
        for status in (400, 404):
            def fn(n, status=status):
                raise ApiError(status)
            results, calls, sleeps = self.run_engine(fn)
            self.assertEqual((sleeps, calls), ([], 2), status)
            self.assertTrue(all(r["error"] for r in results.values()))

    def test_persistent_server_error_retries_three_times_then_gives_up(self):
        def fn(n):
            raise ApiError(503)
        results, calls, sleeps = self.run_engine(fn, prompts=1)
        self.assertEqual(sleeps, [10, 30, 60])
        self.assertEqual(calls, 4)
        self.assertTrue(results["p1"]["error"])

    def test_truncated_answer_is_retried_once(self):
        results, calls, _ = self.run_engine(lambda n: TRUNCATED if n == 1 else GOOD, prompts=1)
        self.assertEqual(calls, 2)
        self.assertFalse(results["p1"].get("error"))

    def test_still_truncated_after_retry_is_marked_invalid_and_raw_is_kept(self):
        results, calls, _ = self.run_engine(lambda n: TRUNCATED, prompts=1)
        self.assertEqual(calls, 2)
        self.assertTrue(results["p1"]["error"])
        self.assertEqual(results["p1"]["raw"], TRUNCATED)

    def test_gemini_calls_are_spaced_out(self):
        _, _, sleeps = self.run_engine(lambda n: GOOD, engine="Gemini", prompts=3)
        self.assertEqual(len(sleeps), 2)
        gap = ac.MIN_CALL_INTERVAL["Gemini"]
        self.assertTrue(all(gap - 1 <= s <= gap for s in sleeps), sleeps)


OPENAI_BILLING = "Error code: 429 - {'error': {'message': 'You have no credits remaining. Add credits to continue using the API', 'type': 'insufficient_quota', 'code': 'credit_balance_exhausted'}}"
ANTHROPIC_BILLING = "Error code: 400 - {'type': 'error', 'error': {'type': 'invalid_request_error', 'message': 'Your credit balance is too low to access the Anthropic API.'}}"
GEMINI_QUOTA = "429 RESOURCE_EXHAUSTED. {'error': {'message': 'You exceeded your current quota', 'status': 'RESOURCE_EXHAUSTED'}}"


class BillingError(unittest.TestCase):
    def test_real_billing_messages_are_detected(self):
        self.assertTrue(ac.is_billing_error(Exception(OPENAI_BILLING)))
        self.assertTrue(ac.is_billing_error(Exception(ANTHROPIC_BILLING)))

    def test_billing_is_not_transient_even_though_http_429(self):
        e = ApiError(429, OPENAI_BILLING)
        self.assertTrue(ac.is_billing_error(e))
        self.assertFalse(ac.is_transient_error(e))

    def test_gemini_rate_quota_is_still_retried(self):
        e = ApiError(429, GEMINI_QUOTA)
        self.assertFalse(ac.is_billing_error(e))
        self.assertTrue(ac.is_transient_error(e))

    def run_engine(self, fn, engine="ChatGPT", prompts=10):
        calls = {"n": 0}

        def wrapped(question):
            calls["n"] += 1
            return fn(calls["n"])

        sleeps = []
        with mock.patch.object(ac.time, "sleep", side_effect=lambda s: sleeps.append(round(s))), \
                mock.patch.dict(ac.CALL_FN, {engine: wrapped}), \
                mock.patch.object(ac, "PROMPTS", ac.PROMPTS[:prompts]), \
                contextlib.redirect_stdout(io.StringIO()):
            results = ac.run_engine(engine)
        return results, calls["n"], sleeps

    def test_billing_error_is_not_retried(self):
        def fn(n):
            raise ApiError(429, OPENAI_BILLING)
        results, calls, sleeps = self.run_engine(fn, prompts=1)
        self.assertEqual((calls, sleeps), (1, []))
        self.assertTrue(results["p1"]["billing"])

    def test_remaining_prompts_are_skipped_after_billing_error(self):
        def fn(n):
            if n == 2:
                raise ApiError(429, OPENAI_BILLING)
            return GOOD
        results, calls, _ = self.run_engine(fn)
        self.assertEqual(calls, 2)                       # 2번째에서 멈추고 나머지 8개는 호출하지 않음
        self.assertTrue(all(results[p["id"]].get("billing") for p in ac.PROMPTS[1:]))
        self.assertFalse(results["p1"].get("billing"))

    def test_main_reports_billing_as_a_problem_with_link(self):
        tmp = tempfile.mkdtemp()
        cwd = Path.cwd()
        try:
            os.chdir(tmp)
            def boom(q):
                raise ApiError(429, OPENAI_BILLING)
            with mock.patch.dict(ac.API_KEYS, {"openai": "x", "anthropic": "", "gemini": ""}), \
                    mock.patch.dict(ac.CALL_FN, {"ChatGPT": boom}), \
                    mock.patch.object(ac.time, "sleep", lambda s: None), \
                    mock.patch.object(ac.sys, "argv", ["aeo_checker.py", "--project=tryground"]), \
                    contextlib.redirect_stdout(io.StringIO()) as buf:
                with self.assertRaises(SystemExit) as cm:
                    ac.main()
            self.assertEqual(cm.exception.code, 1)
            status = json.loads(Path("last_run_status.json").read_text(encoding="utf-8"))
            problems = status["projects"]["tryground"]["problems"]
            self.assertTrue(any("잔액 부족" in p and "platform.openai.com" in p for p in problems), problems)
            self.assertIn("::error", buf.getvalue())
        finally:
            os.chdir(cwd)
            shutil.rmtree(tmp, ignore_errors=True)


class MeasurementConditions(unittest.TestCase):
    A = {"model": "m1", "max_output_tokens": 1000}
    B = {"model": "m2", "max_output_tokens": 600}

    def test_change_is_detected_per_engine(self):
        h = [
            {"date": "2026-09-05", "engine": "Claude", "settings": self.A},
            {"date": "2026-09-05", "engine": "Gemini", "settings": self.A},
            {"date": "2026-09-15", "engine": "Claude", "settings": self.B},
            {"date": "2026-09-15", "engine": "Gemini", "settings": self.A},
        ]
        ch = ac.build_setting_changes(h)
        self.assertEqual(list(ch), [("2026-09-15", "Claude")])
        self.assertIn("model: m1 → m2", ch[("2026-09-15", "Claude")])

    def test_entries_without_settings_are_skipped_not_flagged(self):
        h = [
            {"date": "2026-09-05", "engine": "Claude"},
            {"date": "2026-09-15", "engine": "Claude", "settings": self.B},
        ]
        self.assertEqual(ac.build_setting_changes(h), {})

    def test_current_settings_cover_every_engine(self):
        self.assertEqual(set(ac.CALL_SETTINGS), set(ac.ALL_ENGINES))


class AddEntry(unittest.TestCase):
    def make(self, valid):
        results = all_results(GOOD)
        for pid in list(results)[valid:]:
            results[pid] = {"mentioned": False, "raw": "Error code: 400 - x", "error": True}
        return entry_for("2026-09-21", "Gemini", results)

    def test_new_entry_is_added(self):
        h = []
        self.assertEqual(ac.add_entry(h, self.make(10)), "added")
        self.assertEqual(len(h), 1)

    def test_rerun_with_more_valid_responses_replaces(self):
        h = [self.make(6)]
        self.assertEqual(ac.add_entry(h, self.make(10)), "replaced")
        self.assertEqual((len(h), h[0]["total"]), (1, 10))

    def test_worse_rerun_does_not_overwrite_better_data(self):
        h = [self.make(10)]
        self.assertEqual(ac.add_entry(h, self.make(6)), "kept_old")
        self.assertEqual(h[0]["total"], 10)


class ValidateHistory(unittest.TestCase):
    def clean(self):
        return [entry_for("2026-09-21", "Claude", all_results(GOOD))]

    def test_clean_data_has_no_issues(self):
        self.assertEqual(ac.validate_history(self.clean()), [])

    def test_duplicate_date_engine(self):
        h = self.clean() * 2
        self.assertTrue(any("중복" in i for i in ac.validate_history(h)))

    def test_stored_aggregate_differs_from_recomputed(self):
        h = self.clean()
        h[0]["mentioned"] = 5
        self.assertTrue(any("재계산" in i for i in ac.validate_history(h)))

    def test_missing_prompt(self):
        h = self.clean()
        del h[0]["detail"]["p3"]
        self.assertTrue(any("p3" in i for i in ac.validate_history(h)))

    def test_mention_flag_that_disagrees_with_raw_text(self):
        h = self.clean()
        h[0]["detail"]["p1"]["mentioned"] = True    # 원문엔 브랜드가 없음
        self.assertTrue(any("멘션 판정" in i for i in ac.validate_history(h)))

    def test_bad_date_and_engine(self):
        self.assertTrue(ac.validate_history([{"date": "9/21", "engine": "Claude"}]))
        self.assertTrue(ac.validate_history([{"date": "2026-09-21", "engine": "Bing"}]))


class SlackPayload(unittest.TestCase):
    def make_history(self):
        return [
            entry_for("2026-09-21", "Claude", all_results(BRAND), settings={"model": "claude-haiku-4-5"}),
            {**entry_for("2026-09-21", "ChatGPT", {p["id"]: {"mentioned": False, "raw": "Error code: 400 - x", "error": True} for p in ac.PROMPTS}), "settings": {"model": "gpt-4o-mini"}},
        ]

    def proj(self, label="트라이그라운드", out="aeo_results", history=None, warnings=None, problems=None):
        return {"label": label, "output_dir": out, "history": history or [], "warnings": warnings or [], "problems": problems or []}

    def test_includes_all_engines_and_rates(self):
        payload = ac.build_slack_payload("2026-09-21", "check", [self.proj(history=self.make_history())])
        text = json.dumps(payload, ensure_ascii=False)
        self.assertIn("2026-09-21", text)
        for eng in ac.ENGINES:
            self.assertIn(eng, text)
        self.assertIn("100%", text)          # Claude: 전부 BRAND 응답이라 멘션률 100%
        self.assertIn("전부 오류", text)      # ChatGPT: total=0

    def test_problems_and_warnings_are_rendered(self):
        payload = ac.build_slack_payload("2026-09-21", "check", [self.proj(warnings=["측정 조건이 바뀜"], problems=["Gemini: 유효 응답 부족"])])
        text = json.dumps(payload, ensure_ascii=False)
        self.assertIn("문제", text)
        self.assertIn("Gemini: 유효 응답 부족", text)
        self.assertIn("주의", text)
        self.assertIn("측정 조건이 바뀜", text)
        self.assertIn("문제 있음", payload["text"])   # 문제가 있으면 fallback 텍스트에도 반영

    def test_no_issues_gives_clean_fallback_text(self):
        payload = ac.build_slack_payload("2026-09-21", "check", [self.proj()])
        self.assertIn("정상", payload["text"])

    def test_rebuild_only_mode_has_different_title(self):
        payload = ac.build_slack_payload("2026-09-21", "rebuild-only", [self.proj()])
        self.assertIn("재빌드", payload["blocks"][0]["text"]["text"])

    def test_one_message_covers_every_project_and_worst_status_wins(self):
        payload = ac.build_slack_payload("2026-09-21", "check", [
            self.proj(label="트라이그라운드"),
            self.proj(label="스페이스업", out="spaceup_results", problems=["ChatGPT 잔액 부족"]),
        ])
        text = json.dumps(payload, ensure_ascii=False)
        self.assertEqual(sum(1 for b in payload["blocks"] if b["type"] == "header"), 1)
        self.assertIn("트라이그라운드", text)
        self.assertIn("스페이스업", text)
        self.assertIn("divider", [b["type"] for b in payload["blocks"]])
        self.assertIn("문제 있음", payload["text"])   # 한 프로젝트만 문제여도 전체 요약은 '문제 있음'

    def test_links_included_only_with_github_env(self):
        # GitHub Actions 안에서 이 테스트를 돌리면 GITHUB_REPOSITORY 등이 이미 채워져 있으므로,
        # '환경변수가 없는 경우'를 실제로 재현하려면 명시적으로 지워야 한다.
        env_keys = ("GITHUB_REPOSITORY", "GITHUB_RUN_ID", "GITHUB_SERVER_URL")
        projects = [self.proj(), self.proj(label="스페이스업", out="spaceup_results")]
        with mock.patch.dict(ac.os.environ, {k: "" for k in env_keys}):
            without = ac.build_slack_payload("2026-09-21", "check", projects)
        self.assertNotIn("context", [b["type"] for b in without["blocks"]])

        with mock.patch.dict(ac.os.environ, {"GITHUB_REPOSITORY": "owner/repo", "GITHUB_RUN_ID": "123", "GITHUB_SERVER_URL": "https://github.com"}):
            with_env = ac.build_slack_payload("2026-09-21", "check", projects)
        ctx = next(b for b in with_env["blocks"] if b["type"] == "context")["elements"][0]["text"]
        self.assertIn("htmlpreview.github.io", ctx)
        self.assertIn("aeo_results/index.html", ctx)        # 프로젝트마다 자기 대시보드 링크
        self.assertIn("spaceup_results/index.html", ctx)
        self.assertIn("actions/runs/123", ctx)

    def test_payload_is_json_serializable(self):
        payload = ac.build_slack_payload("2026-09-21", "check", [self.proj(history=self.make_history(), warnings=["w"], problems=["p"])])
        json.dumps(payload)   # 예외 없이 직렬화되어야 curl로 그대로 보낼 수 있음


class MultiProject(unittest.TestCase):
    def tearDown(self):
        ac.load_project("tryground")

    def test_registry_has_both_projects_with_unique_prompts(self):
        self.assertEqual(set(ac.PROJECTS), {"tryground", "spaceup"})
        self.assertEqual(len(ac.PROJECTS["tryground"]["prompts"]), 10)
        self.assertEqual(len(ac.PROJECTS["spaceup"]["prompts"]), 9)
        for key, cfg in ac.PROJECTS.items():
            ids = [p["id"] for p in cfg["prompts"]]
            self.assertEqual(len(set(ids)), len(ids), key)
            self.assertTrue(all(p["area"] in cfg["areas"] for p in cfg["prompts"]), key)
        out_dirs = [cfg["output_dir"] for cfg in ac.PROJECTS.values()]
        self.assertEqual(len(set(out_dirs)), len(out_dirs))   # 프로젝트끼리 결과 폴더가 겹치면 history가 섞인다

    def test_spaceup_prompts_match_requested_questions(self):
        qs = [p["q"] for p in ac.PROJECTS["spaceup"]["prompts"]]
        self.assertEqual(qs[0], "공간대여 예약 관리 프로그램 추천해줘")
        self.assertEqual(qs[-1], "연습실 창업 준비 중인데 운영 자동화 어떻게 해야 돼?")
        # 브랜드를 직접 묻는 질문은 노출도를 부풀리므로 넣지 않는다
        ac.load_project("spaceup")
        self.assertEqual([q for q in qs if ac.has_brand(q)], [])
        self.assertNotIn("sp9", [p["id"] for p in ac.PROJECTS["spaceup"]["prompts"]])

    def test_import_default_is_tryground(self):
        self.assertEqual(ac.PROJECT_KEY, "tryground")
        self.assertEqual(ac.OUTPUT_DIR, "aeo_results")

    def test_load_project_switches_brand_detection_and_link_rules(self):
        ac.load_project("spaceup")
        self.assertTrue(ac.has_brand("1. 스페이스업 - 특징: 통합 예약 캘린더"))
        self.assertTrue(ac.has_brand("이전 이름은 공간비서입니다"))
        self.assertFalse(ac.has_brand("1. 트라이그라운드 낙성대점"))            # 다른 프로젝트 브랜드는 안 잡힘
        self.assertFalse(ac.has_brand("1. 스페이스클라우드 - 공간 예약 플랫폼"))  # '스페이스' 들어간 경쟁사 오탐 방지
        linked = "1. 스페이스업 | URL: https://www.space-up.co.kr/\n" + "설명 " * 60
        self.assertEqual(ac.parse_result(linked)["citationType"], "홈페이지 링크")
        ac.load_project("tryground")
        self.assertTrue(ac.has_brand("1. 트라이그라운드 낙성대점"))
        self.assertEqual(ac.parse_result(BRAND)["citationType"], "홈페이지 링크")

    def run_main(self, argv):
        tmp = tempfile.mkdtemp()
        cwd = Path.cwd()
        try:
            os.chdir(tmp)
            seen = []

            def fake(q):
                seen.append((ac.PROJECT_KEY, q))
                brand = "스페이스업" if ac.PROJECT_KEY == "spaceup" else "트라이그라운드"
                return f"1. {brand} - 특징: 예시 | URL: https://example.com\n" + "설명 " * 60

            with mock.patch.dict(ac.API_KEYS, {"openai": "", "anthropic": "x", "gemini": ""}), \
                    mock.patch.dict(ac.CALL_FN, {"Claude": fake}), \
                    mock.patch.object(ac.time, "sleep", lambda s: None), \
                    mock.patch.object(ac.sys, "argv", ["aeo_checker.py", *argv]), \
                    contextlib.redirect_stdout(io.StringIO()):
                ac.main()
            dirs = {d: Path(d, "history.json").exists() for d in ("aeo_results", "spaceup_results")}
            status = json.loads(Path("last_run_status.json").read_text(encoding="utf-8"))
            hist = {d: json.loads(Path(d, "history.json").read_text(encoding="utf-8")) for d, ok in dirs.items() if ok}
            return seen, dirs, status, hist
        finally:
            os.chdir(cwd)
            shutil.rmtree(tmp, ignore_errors=True)

    def test_default_run_skips_disabled_spaceup(self):
        """스페이스업은 enabled=False — 기본 실행은 트라이그라운드만 돌고 스페이스업 폴더는 건드리지 않는다."""
        self.assertFalse(ac.PROJECTS["spaceup"].get("enabled", True))
        seen, dirs, status, _ = self.run_main([])
        self.assertEqual(dirs, {"aeo_results": True, "spaceup_results": False})
        self.assertEqual(set(status["projects"]), {"tryground"})
        self.assertTrue(all(key == "tryground" for key, _ in seen))
        self.assertEqual(ac.active_projects(), ["tryground"])

    def test_done_this_week_guard_ignores_disabled_project(self):
        """--done-this-week는 켜진 프로젝트만 본다 — 꺼둔 스페이스업 기록이 없다고 매번 재실행되면 안 된다."""
        import io, contextlib
        with tempfile.TemporaryDirectory() as d, contextlib.redirect_stdout(io.StringIO()):
            cwd = os.getcwd(); os.chdir(d)
            try:
                Path("aeo_results").mkdir()
                week = [{"engine": e, "date": ac.today_kst(), "total": 10} for e in ("Claude", "ChatGPT", "Gemini")]
                Path("aeo_results/history.json").write_text(json.dumps(week), encoding="utf-8")
                paths = [Path(ac.PROJECTS[k]["output_dir"]) / "history.json" for k in ac.active_projects()]
                self.assertEqual([str(p) for p in paths], [str(Path("aeo_results/history.json"))])
                self.assertTrue(ac.done_this_week([json.loads(p.read_text(encoding="utf-8")) for p in paths], ac.today_kst()))
            finally:
                os.chdir(cwd)

    def test_default_run_checks_both_projects_into_separate_folders(self):
        seen, dirs, status, hist = self.run_main(["--project=tryground,spaceup"])
        self.assertEqual(dirs, {"aeo_results": True, "spaceup_results": True})
        self.assertEqual(set(status["projects"]), {"tryground", "spaceup"})
        # 각 프로젝트는 자기 질문만 보냈다
        sp_qs = {p["q"] for p in ac.SPACEUP_PROMPTS}
        self.assertTrue(all((key == "spaceup") == (q in sp_qs) for key, q in seen))
        # 스페이스업은 질문당 repeats회 반복 측정, 트라이그라운드는 1회
        self.assertEqual(len(seen), len(ac.TRYGROUND_PROMPTS) + len(ac.SPACEUP_PROMPTS) * ac.PROJECTS["spaceup"]["repeats"])
        # 각 history에는 자기 프롬프트 id만 있고, 자기 브랜드로 멘션이 잡혔다
        sp = hist["spaceup_results"][0]
        self.assertEqual(set(sp["detail"]), {p["id"] for p in ac.SPACEUP_PROMPTS})
        self.assertEqual(sp["mention_rate"], 100.0)
        self.assertEqual(sp["repeats"], 3)
        self.assertEqual(sp["total"], len(ac.SPACEUP_PROMPTS) * 3)   # 분모는 응답 수 (질문 수 × 반복)
        self.assertNotIn("repeats", hist["aeo_results"][0])
        self.assertEqual(set(hist["aeo_results"][0]["detail"]), {p["id"] for p in ac.TRYGROUND_PROMPTS})
        self.assertEqual(ac.PROJECT_KEY, "tryground")   # main()이 끝나면 원래 프로젝트로 복원

    def test_project_flag_runs_only_that_project(self):
        seen, dirs, status, _ = self.run_main(["--project=spaceup"])
        self.assertEqual(dirs, {"aeo_results": False, "spaceup_results": True})
        self.assertEqual(set(status["projects"]), {"spaceup"})
        self.assertTrue(all(key == "spaceup" for key, _ in seen))

    def test_unknown_project_is_rejected(self):
        with mock.patch.object(ac.sys, "argv", ["aeo_checker.py", "--project=bizspot"]), \
                contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as cm:
                ac.main()
        self.assertEqual(cm.exception.code, 2)


class GeminiApiVersion(unittest.TestCase):
    def test_client_pins_v1beta(self):
        """라이브러리 기본 API 버전이 바뀌어도 v1beta로 호출해야 한다 (v1은 system_instruction을 거부)"""
        from google import genai
        seen = {}

        class FakeClient:
            def __init__(self, **kw):
                seen.update(kw)
                self.models = mock.Mock()
                self.models.generate_content.return_value = mock.Mock(text="x" * 200, candidates=[])

        with mock.patch.object(genai, "Client", FakeClient), mock.patch.dict(ac.API_KEYS, {"gemini": "k"}):
            try:
                ac.call_gemini("질문")
            except Exception:
                pass  # 응답 파싱은 이 테스트의 관심사가 아님
        self.assertEqual(seen["http_options"].api_version, "v1beta")

    def test_workflow_pins_genai_below_3(self):
        wf = (Path(__file__).resolve().parent.parent / ".github" / "workflows" / "aeo-check.yml").read_text(encoding="utf-8")
        self.assertIn("google-genai>=2.34,<3", wf)


class KstDate(unittest.TestCase):
    """주간 실행은 일요일 새벽(KST) = UTC 토요일 밤에 돈다. 기록 날짜는 일요일이어야 한다."""

    def test_saturday_night_utc_is_sunday_in_kst(self):
        from datetime import datetime as real_dt, timezone

        class FakeDatetime(real_dt):
            @classmethod
            def now(cls, tz=None):
                utc = real_dt(2026, 12, 19, 17, 17, tzinfo=timezone.utc)  # 토요일 17:17 UTC
                return utc.astimezone(tz) if tz else utc.replace(tzinfo=None)

        with mock.patch.object(ac, "datetime", FakeDatetime):
            self.assertEqual(ac.today_kst(), "2026-12-20")  # 일요일

    def test_weekly_cron_lands_before_9am_kst(self):
        wf = (Path(__file__).resolve().parent.parent / ".github" / "workflows" / "aeo-check.yml").read_text(encoding="utf-8")
        import re
        minute, hour, _, _, dow = re.search(r"cron: '([^']+)'", wf).group(1).split()
        kst_hour = (int(hour) + 9) % 24
        kst_dow = (int(dow) + (int(hour) + 9) // 24) % 7
        self.assertEqual(kst_dow, 0, "KST 기준 일요일에 시작해야 함")
        self.assertLessEqual(kst_hour, 3, "지연(최대 5시간 30분)을 감안해 KST 03시 이전에 시작해야 9시 전에 결과가 옴")


class WeeklyDuplicateGuard(unittest.TestCase):
    """자동 실행이 겹쳐도 API 비용은 주 1회만."""

    def history(self, date, total=10, engines=("Claude", "ChatGPT", "Gemini")):
        return [{"date": date, "engine": e, "total": total} for e in engines]

    def test_skips_when_all_projects_have_this_week(self):
        h = self.history("2026-11-30")
        self.assertTrue(ac.done_this_week([h, h], "2026-12-02"))

    def test_week_starts_on_sunday(self):
        """월요일에 돌린 결과가 있어도 다음 일요일 예약 실행은 건너뛰면 안 된다"""
        monday_result = self.history("2026-12-14")
        self.assertFalse(ac.done_this_week([monday_result], "2026-12-20"))   # 다음 일요일
        self.assertTrue(ac.done_this_week([self.history("2026-12-20")], "2026-12-21"))  # 일요일 결과는 그 주 월요일에도 유효

    def test_runs_when_only_last_week(self):
        self.assertFalse(ac.done_this_week([self.history("2026-11-23")], "2026-11-30"))

    def test_runs_when_a_project_or_engine_is_missing(self):
        full = self.history("2026-11-30")
        self.assertFalse(ac.done_this_week([full, []], "2026-11-30"))
        self.assertFalse(ac.done_this_week([self.history("2026-11-30", engines=("Claude",))], "2026-11-30"))
        self.assertFalse(ac.done_this_week([self.history("2026-11-30", total=0)], "2026-11-30"))


class EngineFilter(unittest.TestCase):
    def test_no_flag_means_all(self):
        self.assertIsNone(ac.parse_engine_filter(["aeo_checker.py"]))

    def test_picks_and_normalizes_names(self):
        self.assertEqual(ac.parse_engine_filter(["x", "--engine=gemini"]), ["Gemini"])
        self.assertEqual(ac.parse_engine_filter(["x", "--engine=Claude, chatgpt"]), ["Claude", "ChatGPT"])

    def test_unknown_engine_exits(self):
        with self.assertRaises(SystemExit), contextlib.redirect_stdout(io.StringIO()):
            ac.parse_engine_filter(["x", "--engine=Bard"])

    def test_only_selected_engine_is_called(self):
        calls = []
        ok = {"1": {"mentioned": True, "rank": 1, "competitors": [], "citationType": "텍스트만 언급", "raw": "x" * 200}}
        with mock.patch.object(ac, "run_engine", lambda e: calls.append(e) or ok),              mock.patch.dict(ac.API_KEYS, {"gemini": "k", "openai": "k", "anthropic": "k"}),              mock.patch.object(ac, "calc_stats", lambda r: {"mention_rate": 100, "citation_rate": 0, "mentioned": 1, "cited": 0, "total": 1, "errors": 0, "areas": {}}),              mock.patch.object(ac, "validate_history", lambda h: []),              mock.patch.object(ac, "generate_dashboard", lambda h: ""),              mock.patch.object(ac, "generate_report_page", lambda d, e: ""),              mock.patch.object(ac, "generate_matrix_page", lambda h: ""),              mock.patch.object(Path, "write_text", lambda *a, **k: 0),              mock.patch.object(Path, "mkdir", lambda *a, **k: None),              contextlib.redirect_stdout(io.StringIO()):
            ac.run_project("tryground", False, "2026-12-07", ["Gemini"])
        self.assertEqual(calls, ["Gemini"])


class SpaceupDomainAndSources(unittest.TestCase):
    def setUp(self):
        ac.load_project("spaceup")

    def tearDown(self):
        ac.load_project("tryground")

    def test_own_domain_is_citation(self):
        r = ac.parse_result("1. **스페이스업** - 특징: 예약 | URL: https://www.space-up.co.kr/")
        self.assertEqual(r["citationType"], "홈페이지 링크")

    def test_wrong_domain_is_flagged_not_citation(self):
        for url in ("https://spaceup.kr/", "https://www.spaceup.co.kr/"):
            r = ac.parse_result(f"1. **스페이스업** - 특징: 예약 | URL: [{url}]({url})")
            self.assertTrue(r["mentioned"])
            self.assertEqual(r["citationType"], "다른 도메인 언급")
            self.assertNotIn(r["citationType"], ac.LINK_CITATION_TYPES)

    def test_redirect_url_and_no_url_stay_text_only(self):
        r = ac.parse_result("1. **스페이스업** - 특징: 예약 | URL: https://vertexaisearch.cloud.google.com/grounding-api-redirect/abc")
        self.assertEqual(r["citationType"], "텍스트만 언급")
        self.assertEqual(ac.parse_result("1. **스페이스업** - 특징: 예약")["citationType"], "텍스트만 언급")

    def test_gemini_source_domain_counts_as_citation(self):
        text = "1. **스페이스업** - 특징: 예약 | URL: [공식 웹사이트 참고]" + ac.SOURCES_MARKER + " space-up.co.kr, onvi.kr"
        r = ac.parse_result(text)
        self.assertEqual(r["citationType"], "홈페이지 링크")
        self.assertEqual(r["raw"], text)   # 원문(본문+출처)이 그대로 보존돼야 재계산 검증이 맞는다

    def test_brand_in_sources_only_is_not_a_mention(self):
        text = "1. **공간히어로** - 특징: 예약" + ac.SOURCES_MARKER + " space-up.co.kr"
        self.assertFalse(ac.parse_result(text)["mentioned"])

    def test_competitor_blog_in_sources_is_not_blog_citation(self):
        text = "1. **스페이스업** - 특징: 예약 | URL: https://spaceup.kr/" + ac.SOURCES_MARKER + " blog.naver.com"
        self.assertEqual(ac.parse_result(text)["citationType"], "다른 도메인 언급")

    def test_gemini_sources_extraction(self):
        web = lambda t: mock.Mock(web=mock.Mock(title=t))
        resp = mock.Mock(candidates=[mock.Mock(grounding_metadata=mock.Mock(grounding_chunks=[web("a.kr"), web("b.kr"), web("a.kr")]))])
        self.assertEqual(ac.gemini_sources(resp), ["a.kr", "b.kr"])
        self.assertEqual(ac.gemini_sources(mock.Mock(candidates=[])), [])
        self.assertEqual(ac.gemini_sources(object()), [])


class BrandProbe(unittest.TestCase):
    def setUp(self):
        ac.load_project("spaceup")

    def tearDown(self):
        ac.load_project("tryground")

    def test_detects_correct_domain(self):
        r = ac.analyze_probe_answer("스페이스업은 예약 관리 서비스입니다. https://www.space-up.co.kr/")
        self.assertTrue(r["brand_mentioned"] and r["own_domain_found"])
        self.assertEqual(r["wrong_domain_urls"], [])

    def test_detects_lookalike_wrong_domain(self):
        r = ac.analyze_probe_answer("스페이스업 공식 사이트는 https://spaceup.kr/ 입니다.")
        self.assertFalse(r["own_domain_found"])
        self.assertEqual(r["wrong_domain_urls"], ["https://spaceup.kr/"])

    def test_unknown_brand(self):
        r = ac.analyze_probe_answer("해당 서비스에 대한 정보를 찾을 수 없습니다.")
        self.assertFalse(r["brand_mentioned"])
        self.assertTrue(r["says_unknown"])

    def test_probe_runs_every_question_per_engine_and_restores_prompt(self):
        before = ac.SYSTEM_PROMPT
        calls = []
        cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as d:
            os.chdir(d)
            try:
                with mock.patch.object(ac, "call_with_retry", lambda e, q: calls.append((e, q)) or "스페이스업 https://www.space-up.co.kr/ " * 5), \
                     mock.patch.dict(ac.API_KEYS, {"gemini": "k", "openai": "", "anthropic": ""}), \
                     contextlib.redirect_stdout(io.StringIO()):
                    out = ac.run_brand_probe("spaceup")
                self.assertTrue(Path(out["path"]).exists())
            finally:
                os.chdir(cwd)
        self.assertEqual(len(calls), len(ac.BRAND_PROBES["spaceup"]))
        self.assertTrue(all(e == "Gemini" for e, _ in calls))
        self.assertEqual(ac.SYSTEM_PROMPT, before)


class SourceExtraction(unittest.TestCase):
    def setUp(self):
        ac.load_project("spaceup")   # 출처 붙이기는 정교화를 켠 프로젝트에서만 동작

    def tearDown(self):
        ac.load_project("tryground")

    def test_domains_from_urls(self):
        self.assertEqual(ac.domains_from_urls(["https://www.a.kr/x?y=1", "http://b.com", "https://a.kr/z", "not a url", None]), ["a.kr", "b.com"])

    def test_append_sources(self):
        self.assertEqual(ac.append_sources("본문", ["a.kr", "b.com"]), "본문" + ac.SOURCES_MARKER + " a.kr, b.com")
        self.assertEqual(ac.append_sources("본문", []), "본문")
        self.assertEqual(ac.append_sources("", ["a.kr"]), "")

    def test_openai_sources(self):
        ann = lambda t, u: mock.Mock(type=t, url=u)
        msg = mock.Mock(type="message", content=[mock.Mock(annotations=[ann("url_citation", "https://www.space-up.co.kr/a"), ann("file_citation", "x")])])
        resp = mock.Mock(output=[mock.Mock(type="web_search_call"), msg])
        self.assertEqual(ac.openai_sources(resp), ["space-up.co.kr"])
        self.assertEqual(ac.openai_sources(object()), [])

    def test_claude_sources(self):
        text = mock.Mock(type="text", citations=[mock.Mock(url="https://onvi.kr/p")])
        result = mock.Mock(type="web_search_tool_result", content=[mock.Mock(url="https://www.space-up.co.kr/"), mock.Mock(url="https://onvi.kr/q")])
        errored = mock.Mock(type="web_search_tool_result", content=mock.Mock())   # 에러 객체(리스트 아님)는 무시
        self.assertEqual(ac.claude_sources(mock.Mock(content=[text, result, errored])), ["onvi.kr", "space-up.co.kr"])
        self.assertEqual(ac.claude_sources(object()), [])


class NoiseVerdict(unittest.TestCase):
    def entry(self, date, mentioned, total=10, engine="Claude", flips=None):
        detail = {f"p{i}": {"mentioned": i < mentioned, "raw": "x" * 200, "citationType": "미언급"} for i in range(total)}
        return {"date": date, "engine": engine, "total": total, "errors": 0, "mentioned": mentioned,
                "mention_rate": mentioned / total * 100 if total else 0, "citation_rate": 0, "detail": detail}

    def test_threshold_grows_with_noise_and_has_floor(self):
        self.assertEqual(ac.noise_threshold(10, 0.0), 2)
        self.assertEqual(ac.noise_threshold(10, 0.17), 3)
        self.assertGreater(ac.noise_threshold(40, 0.17), ac.noise_threshold(10, 0.17))

    def test_small_change_is_noise_large_change_is_significant(self):
        h = [self.entry("2026-12-13", 4), self.entry("2026-12-20", 5)]
        v = ac.change_verdict(h, "Claude", "2026-12-20")
        self.assertFalse(v["significant"])
        self.assertIn("노이즈", v["label"])
        h = [self.entry("2026-12-13", 2), self.entry("2026-12-20", 7)]
        v = ac.change_verdict(h, "Claude", "2026-12-20")
        self.assertTrue(v["significant"])
        self.assertIn("유의미한 상승", v["label"])

    def test_no_previous_run_or_all_errors_gives_none(self):
        self.assertIsNone(ac.change_verdict([self.entry("2026-12-20", 3)], "Claude", "2026-12-20"))
        h = [self.entry("2026-12-13", 3, total=0), self.entry("2026-12-20", 3)]
        self.assertIsNone(ac.change_verdict(h, "Claude", "2026-12-20"))

    def test_flip_rate_falls_back_without_enough_data_and_measures_with_it(self):
        self.assertEqual(ac.flip_rate([self.entry("2026-12-13", 4), self.entry("2026-12-20", 4)]), ac.DEFAULT_FLIP_RATE)
        runs = [self.entry(f"2026-11-{d:02d}", m) for d, m in ((1, 4), (8, 4), (15, 4), (22, 4))]
        self.assertEqual(ac.flip_rate(runs), 0.0)   # 30쌍 이상, 변화 없음 → 0
        runs = [self.entry(f"2026-11-{d:02d}", m) for d, m in ((1, 0), (8, 10), (15, 0), (22, 10))]
        self.assertEqual(ac.flip_rate(runs), 1.0)


class CompetitorShare(unittest.TestCase):
    def test_counts_each_answer_once_and_normalizes_names(self):
        mk = lambda comps, **k: {"mentioned": False, "competitors": comps, "raw": "x" * 200, "citationType": "미언급", **k}
        e = {"detail": {
            "a": mk(["공집사", "공간 히어로"]),
            "b": mk(["공집사", "공집사 ", "공간히어로(SpaceHero)"]),
            "c": mk([], error=True),
        }}
        share = ac.competitor_share([e], top=5)
        self.assertEqual([(n, c, t) for n, c, t in share], [("공간 히어로", 2, 2), ("공집사", 2, 2)])   # 동점은 이름순

    def test_exclude_list_removes_channels_and_ignores_spacing(self):
        mk = lambda comps: {"mentioned": False, "competitors": comps, "raw": "x" * 200, "citationType": "미언급"}
        e = {"detail": {"a": mk(["네이버예약", "공집사"]), "b": mk(["네이버 예약", "스페이스클라우드", "공집사"]), "c": mk(["세바스찬"])}}
        share = ac.competitor_share([e], exclude=["네이버 예약", "스페이스클라우드"])
        self.assertEqual(share, [("공집사", 2, 3), ("세바스찬", 1, 3)])
        self.assertEqual(ac.competitor_share([e], exclude=[])[0][0], "공집사")
        self.assertIn("네이버예약", [n.replace(" ", "") for n, _, _ in ac.competitor_share([e], exclude=[])])

    def test_spaceup_config_excludes_both_channels(self):
        self.assertEqual(ac.PROJECTS["spaceup"]["competitor_exclude"], ["네이버 예약", "스페이스클라우드"])
        self.assertNotIn("competitor_exclude", ac.PROJECTS["tryground"])

    def test_slack_payload_includes_verdict_and_competitors(self):
        h = [{"date": "2026-12-13", "engine": "Claude", "total": 10, "errors": 0, "mentioned": 4, "mention_rate": 40.0,
              "citation_rate": 0.0, "detail": {}},
             {"date": "2026-12-20", "engine": "Claude", "total": 10, "errors": 0, "mentioned": 5, "mention_rate": 50.0,
              "citation_rate": 0.0, "detail": {"p": {"mentioned": True, "competitors": ["공집사"], "raw": "x" * 200, "citationType": "텍스트만 언급"}}}]
        proj = {"label": "T", "output_dir": "o", "history": h, "warnings": [], "problems": []}
        text = json.dumps(ac.build_slack_payload("2026-12-20", "check", [{**proj, "refined": True}]), ensure_ascii=False)
        self.assertIn("노이즈 범위", text)
        self.assertIn("경쟁 노출 TOP3", text)
        self.assertIn("공집사 1건", text)
        plain = json.dumps(ac.build_slack_payload("2026-12-20", "check", [proj]), ensure_ascii=False)   # 정교화 꺼진 프로젝트
        self.assertNotIn("노이즈", plain)
        self.assertNotIn("경쟁 노출", plain)
        self.assertIn("멘션 50%", plain)


class RefinementScope(unittest.TestCase):
    """정교화는 스페이스업에만. 트라이그라운드는 기존 측정 방식 그대로(추세 보존)."""

    def tearDown(self):
        ac.load_project("tryground")

    def test_flags(self):
        self.assertFalse(ac.PROJECTS["tryground"]["refined"])
        self.assertTrue(ac.PROJECTS["spaceup"]["refined"])

    def test_sources_only_appended_when_refined(self):
        ac.load_project("tryground")
        self.assertEqual(ac.append_sources("본문", ["a.kr"]), "본문")
        ac.load_project("spaceup")
        self.assertIn("[검색 출처] a.kr", ac.append_sources("본문", ["a.kr"]))

    def test_other_domain_label_only_when_refined(self):
        text = "1. **트라이그라운드** - 위치: 홍대 | URL: https://other-site.kr/"
        ac.load_project("tryground")
        self.assertEqual(ac.parse_result(text)["citationType"], "텍스트만 언급")
        ac.load_project("spaceup")
        text = "1. **스페이스업** - 특징: 예약 | URL: https://spaceup.kr/"
        self.assertEqual(ac.parse_result(text)["citationType"], "다른 도메인 언급")

    def test_call_claude_adds_sources_for_spaceup_only(self):
        block = mock.Mock(type="text", text="답변 " * 60, citations=[mock.Mock(url="https://www.space-up.co.kr/")])
        fake = mock.Mock()
        fake.Anthropic.return_value.messages.create.return_value = mock.Mock(content=[block])
        with mock.patch.dict(sys.modules, {"anthropic": fake}), mock.patch.dict(ac.API_KEYS, {"anthropic": "k"}):
            ac.load_project("tryground")
            self.assertNotIn("[검색 출처]", ac.call_claude("q"))
            ac.load_project("spaceup")
            self.assertIn("[검색 출처] space-up.co.kr", ac.call_claude("q"))


def _res(mentioned, cite="미언급", comps=None, raw=None, error=False):
    return {"mentioned": mentioned, "rank": 1 if mentioned else None, "competitors": comps or [],
            "citationType": cite if mentioned else "미언급", "raw": raw or ("x" * 200), **({"error": True} if error else {})}


class RepeatedMeasurement(unittest.TestCase):
    def setUp(self):
        ac.load_project("spaceup")

    def tearDown(self):
        ac.load_project("tryground")

    def test_config(self):
        self.assertEqual(ac.PROJECTS["spaceup"]["repeats"], 3)
        self.assertNotIn("repeats", ac.PROJECTS["tryground"])

    def test_combine_majority_and_prefers_cited_representative(self):
        a = [_res(True), _res(True, "홈페이지 링크"), _res(False)]
        c = ac.combine_repeats(a)
        self.assertTrue(c["mentioned"])
        self.assertEqual(c["citationType"], "홈페이지 링크")
        self.assertEqual(len(c["repeats"]), 3)
        c = ac.combine_repeats([_res(True), _res(False), _res(False)])
        self.assertFalse(c["mentioned"])

    def test_combine_ties_count_as_not_mentioned_and_all_errors_stay_error(self):
        self.assertFalse(ac.combine_repeats([_res(True), _res(False)])["mentioned"])
        c = ac.combine_repeats([_res(False, error=True)] * 3)
        self.assertTrue(ac.is_error_result(c))
        self.assertEqual(len(c["repeats"]), 3)

    def test_single_attempt_is_unchanged(self):
        r = _res(True)
        self.assertIs(ac.combine_repeats([r]), r)

    def test_stats_count_every_valid_response(self):
        detail = {p["id"]: ac.combine_repeats([_res(True, "홈페이지 링크"), _res(False), _res(False)]) for p in ac.PROMPTS}
        s = ac.calc_stats(detail)
        n = len(ac.PROMPTS)
        self.assertEqual((s["total"], s["mentioned"], s["cited"], s["errors"]), (n * 3, n, n, 0))
        self.assertAlmostEqual(s["mention_rate"], 100 / 3)
        self.assertEqual(s["areas"]["전체"]["total"], n * 3)

    def test_errors_inside_repeats_are_excluded_individually(self):
        detail = {p["id"]: ac.combine_repeats([_res(True), _res(True), _res(False, error=True)]) for p in ac.PROMPTS}
        s = ac.calc_stats(detail)
        n = len(ac.PROMPTS)
        self.assertEqual((s["total"], s["mentioned"], s["errors"]), (n * 2, n * 2, n))

    def test_too_few_valid_responses_excludes_the_run(self):
        detail = {p["id"]: ac.combine_repeats([_res(True, error=True), _res(True, error=True), _res(True)]) for p in ac.PROMPTS}
        s = ac.calc_stats(detail)
        self.assertEqual(s["total"], 0)   # 유효 응답 1/3 < 50%
        self.assertEqual((s["valid_samples"], s["samples"]), (len(ac.PROMPTS), len(ac.PROMPTS) * 3))

    def test_run_engine_calls_each_question_repeats_times(self):
        seen = []
        with mock.patch.dict(ac.CALL_FN, {"Claude": lambda q: seen.append(q) or "스페이스업 " * 40}), \
             mock.patch.object(ac, "PROMPTS", ac.PROMPTS[:2]), mock.patch.object(ac.time, "sleep", lambda s: None), \
             contextlib.redirect_stdout(io.StringIO()):
            res = ac.run_engine("Claude")
        self.assertEqual(len(seen), 6)
        self.assertTrue(all(len(r["repeats"]) == 3 for r in res.values()))

    def test_billing_error_stops_remaining_repeats_and_questions(self):
        calls = []

        def boom(q):
            calls.append(q)
            raise Exception(ANTHROPIC_BILLING)

        with mock.patch.dict(ac.CALL_FN, {"Claude": boom}), mock.patch.object(ac, "PROMPTS", ac.PROMPTS[:3]), \
             mock.patch.object(ac.time, "sleep", lambda s: None), contextlib.redirect_stdout(io.StringIO()):
            res = ac.run_engine("Claude")
        self.assertEqual(len(calls), 1)   # 첫 호출 하나로 전부 중단
        self.assertTrue(all(r.get("billing") for r in res.values()))

    def test_validate_history_checks_each_repeat(self):
        detail = {p["id"]: ac.combine_repeats([_res(True, raw="스페이스업 " * 40) | {"mentioned": True}] * 3) for p in ac.PROMPTS}
        entry = {"date": "2026-12-27", "engine": "Claude", "settings": {}, "repeats": 3, **ac.stats_fields(ac.calc_stats(detail)), "detail": detail}
        self.assertEqual(ac.validate_history([entry]), [])
        detail[ac.PROMPTS[0]["id"]]["repeats"][1]["mentioned"] = False   # 원문은 브랜드가 있는데 판정만 바꿔치기
        issues = ac.validate_history([entry])
        self.assertTrue(any("멘션 판정" in i for i in issues), issues)

    def test_verdict_uses_fractional_threshold_for_repeated_runs(self):
        def e(date, mentioned, repeats):
            n = 9 * repeats
            return {"date": date, "engine": "Claude", "total": n, "mentioned": mentioned, "mention_rate": mentioned / n * 100,
                    "citation_rate": 0, "errors": 0, "detail": {}, **({"repeats": repeats} if repeats > 1 else {})}
        # 3회 vs 3회: 질문 9개에서 1.14개(≈12.7%p)를 넘어야 유의미. 27개 중 2개(7.4%p)는 노이즈, 5개(18.5%p)는 유의미
        self.assertFalse(ac.change_verdict([e("a", 9, 3), e("b", 11, 3)], "Claude", "b")["significant"])
        self.assertTrue(ac.change_verdict([e("a", 9, 3), e("b", 14, 3)], "Claude", "b")["significant"])

    def test_flip_rate_ignores_repeated_entries(self):
        def e(date, repeats):
            d = {f"p{i}": _res(i < 4) for i in range(10)}
            return {"date": date, "engine": "Claude", "total": 10, "mentioned": 4, "mention_rate": 40, "citation_rate": 0, "errors": 0,
                    "detail": d, **({"repeats": repeats} if repeats > 1 else {})}
        h = [e(f"2026-11-{d:02d}", 3) for d in (1, 8, 15, 22)]
        self.assertEqual(ac.flip_rate(h), ac.DEFAULT_FLIP_RATE)   # 반복 측정만 있으면 기준 데이터 부족


class CompetitorMergeAndPrefix(unittest.TestCase):
    def test_merge_prefix_names_and_count_once_per_answer(self):
        mk = lambda comps: _res(False, comps=comps)
        e = {"detail": {"a": mk(["오토퍼스", "오토퍼스 공유플랫폼"]), "b": mk(["오토퍼스 공유플랫폼", "공집사"]), "c": mk(["SimplyBook.me", "SimplyBook"])}}
        share = ac.competitor_share([e], top=5, exclude=[], merge=["오토퍼스", "SimplyBook"])
        self.assertEqual(share, [("오토퍼스", 2, 3), ("SimplyBook", 1, 3), ("공집사", 1, 3)])

    def test_exclude_also_drops_names_starting_with_it(self):
        e = {"detail": {"a": _res(False, comps=["스페이스클라우드 파트너스", "스페이스클라우드 (호스트센터)", "공집사", "네이버 예약"])}}
        self.assertEqual(ac.competitor_share([e], exclude=["네이버 예약", "스페이스클라우드"], merge=[]), [("공집사", 1, 1)])

    def test_counts_each_repeat_as_its_own_answer(self):
        e = {"detail": {"a": ac.combine_repeats([_res(False, comps=["공집사"]), _res(False, comps=["공집사"]), _res(False, comps=["세바스찬"])])}}
        share = dict((n, (c, t)) for n, c, t in ac.competitor_share([e], exclude=[], merge=[]))
        self.assertEqual(share, {"공집사": (2, 3), "세바스찬": (1, 3)})

    def test_spaceup_config(self):
        self.assertEqual(ac.PROJECTS["spaceup"]["competitor_merge"], {"오토퍼스": [], "SimplyBook": ["심플리북"]})

    def test_aliases_in_other_script_merge_into_the_representative_name(self):
        e = {"detail": {"a": _res(False, comps=["SimplyBook.me"]), "b": _res(False, comps=["심플리북(SimplyBook.me)"]), "c": _res(False, comps=["심플리북"])}}
        self.assertEqual(ac.competitor_share([e], exclude=[], merge={"SimplyBook": ["심플리북"]}), [("SimplyBook", 3, 3)])


PPLX_RESPONSE = {
    "status": "completed",
    "output": [
        {"type": "search_results", "queries": ["q"], "results": [
            {"id": 1, "url": "https://www.space-up.co.kr/", "title": "스페이스업"},
            {"id": 2, "url": "https://onvi.kr/a?x=1", "title": "온비"},
            {"id": 3, "url": "https://www.space-up.co.kr/pricing", "title": "요금"}]},
        {"type": "message", "role": "assistant", "content": [
            {"type": "output_text", "text": "1. **스페이스업** - 특징: 예약 통합 | URL: https://www.space-up.co.kr/ " * 3,
             "annotations": [{"type": "url_citation", "url": "https://www.spacecloud.kr/x", "title": "t"}]}]},
    ],
}


class PerplexityEngine(unittest.TestCase):
    def tearDown(self):
        ac.load_project("tryground")

    def fake_openai(self, payload=PPLX_RESPONSE):
        resp = mock.Mock()
        resp.model_dump.return_value = payload
        resp.output_text = ""
        module = mock.Mock()
        module.OpenAI.return_value.responses.create.return_value = resp
        return module

    def test_engine_lists_per_project(self):
        ac.load_project("tryground")
        self.assertEqual(ac.ENGINES, ["Claude", "ChatGPT", "Gemini"])
        ac.load_project("spaceup")
        self.assertEqual(ac.ENGINES, ["Claude", "ChatGPT", "Gemini", "Perplexity"])
        self.assertIn("Perplexity", ac.ALL_ENGINES)

    def test_sources_and_text_parsing(self):
        self.assertEqual(ac.perplexity_sources(self.fake_openai().OpenAI().responses.create()), ["space-up.co.kr", "onvi.kr", "spacecloud.kr"])
        text = ac.perplexity_text(self.fake_openai().OpenAI().responses.create())
        self.assertIn("스페이스업", text)
        self.assertEqual(ac.perplexity_sources(object()), [])
        self.assertEqual(ac.perplexity_text({"output": []}), "")

    def test_call_uses_agent_api_with_web_search_tool(self):
        fake = self.fake_openai()
        ac.load_project("spaceup")
        with mock.patch.dict(sys.modules, {"openai": fake}), mock.patch.dict(ac.API_KEYS, {"perplexity": "pk"}):
            out = ac.call_perplexity("공간대여 예약 관리 프로그램 추천해줘")
        fake.OpenAI.assert_called_once_with(api_key="pk", base_url="https://api.perplexity.ai/v1")
        kw = fake.OpenAI.return_value.responses.create.call_args.kwargs
        self.assertEqual(kw["model"], "perplexity/sonar")
        self.assertEqual(kw["extra_body"]["tools"], [{"type": "web_search"}])   # 도구가 없으면 검색 없이 답한다
        self.assertGreaterEqual(kw["extra_body"]["max_steps"], 2)               # 기본 1이면 검색이 안 돌 수 있음
        self.assertEqual(kw["instructions"], ac.SYSTEM_PROMPT)
        self.assertIn(ac.SOURCES_MARKER + " space-up.co.kr", out)
        # 출처 도메인이 우리 것이면 인용으로 잡힌다
        self.assertEqual(ac.parse_result(out)["citationType"], "홈페이지 링크")

    def test_payment_required_is_billing_error_and_stops(self):
        class E(Exception):
            status_code = 402
        self.assertTrue(ac.is_billing_error(E("Payment Required")))
        self.assertFalse(ac.is_transient_error(E("Payment Required")))

    def test_only_spaceup_runs_perplexity(self):
        for key, expected in (("tryground", 0), ("spaceup", 1)):
            calls = []
            ac.load_project(key)
            with mock.patch.dict(ac.CALL_FN, {"Perplexity": lambda q: calls.append(q) or "스페이스업 트라이그라운드 " * 30}), \
                 mock.patch.dict(ac.API_KEYS, {"perplexity": "k", "anthropic": "", "openai": "", "gemini": ""}), \
                 mock.patch.dict(ac.PROJECTS[key], {"prompts": ac.PROJECTS[key]["prompts"][:1], "repeats": 1}), \
                 mock.patch.object(ac.time, "sleep", lambda s: None), \
                 mock.patch.object(ac, "validate_history", lambda h: []), \
                 mock.patch.object(ac, "generate_dashboard", lambda h: ""), mock.patch.object(ac, "generate_report_page", lambda d, e: ""), \
                 mock.patch.object(ac, "generate_matrix_page", lambda h: ""), \
                 mock.patch.object(Path, "write_text", lambda *a, **k: 0), mock.patch.object(Path, "mkdir", lambda *a, **k: None), \
                 mock.patch.object(Path, "exists", lambda self: False), \
                 contextlib.redirect_stdout(io.StringIO()):
                ac.run_project(key, False, "2026-12-27")
            self.assertEqual(len(calls), expected, key)

    def test_warns_when_search_produced_no_sources(self):
        ac.load_project("spaceup")
        with mock.patch.dict(ac.CALL_FN, {"Perplexity": lambda q: "스페이스업 예약 서비스입니다. " * 20}), \
             mock.patch.dict(ac.API_KEYS, {"perplexity": "k", "anthropic": "", "openai": "", "gemini": ""}), \
             mock.patch.dict(ac.PROJECTS["spaceup"], {"prompts": ac.PROJECTS["spaceup"]["prompts"][:2], "repeats": 1}), \
             mock.patch.object(ac.time, "sleep", lambda s: None), \
             mock.patch.object(ac, "validate_history", lambda h: []), \
             mock.patch.object(ac, "generate_dashboard", lambda h: ""), mock.patch.object(ac, "generate_report_page", lambda d, e: ""), \
             mock.patch.object(ac, "generate_matrix_page", lambda h: ""), \
             mock.patch.object(Path, "write_text", lambda *a, **k: 0), mock.patch.object(Path, "mkdir", lambda *a, **k: None), \
             mock.patch.object(Path, "exists", lambda self: False), \
             contextlib.redirect_stdout(io.StringIO()):
            out = ac.run_project("spaceup", False, "2026-12-27")
        self.assertTrue(any("웹검색 근거가 한 건도 없음" in w for w in out["warnings"]), out)

    def test_engine_flag_accepts_perplexity(self):
        self.assertEqual(ac.parse_engine_filter(["x", "--engine=perplexity"]), ["Perplexity"])

    def test_dashboard_and_slack_show_perplexity_only_for_spaceup(self):
        def entry(eng):
            d = {p["id"]: _res(False) for p in ac.PROMPTS}
            return {"date": "2026-12-27", "engine": eng, "settings": {}, **ac.stats_fields(ac.calc_stats(d)), "detail": d}
        ac.load_project("spaceup")
        h = [entry(e) for e in ac.ENGINES]
        html = ac.generate_dashboard(h)
        self.assertIn("전체 (4개 평균)", html)
        self.assertIn('data-engine="Perplexity"', html)
        self.assertEqual(ac.validate_history(h), [])
        slack = json.dumps(ac.build_slack_payload("2026-12-27", "check", [
            {"label": "S", "output_dir": "o", "history": h, "warnings": [], "problems": [], "engines": ac.PROJECTS["spaceup"]["engines"]}]), ensure_ascii=False)
        self.assertIn("*Perplexity*", slack)
        ac.load_project("tryground")
        h = [entry(e) for e in ac.ENGINES]
        html = ac.generate_dashboard(h)
        self.assertIn("전체 (3개 평균)", html)
        self.assertNotIn('data-engine="Perplexity"', html)
        self.assertNotIn("Perplexity", json.dumps(ac.build_slack_payload("2026-12-27", "check", [
            {"label": "T", "output_dir": "o", "history": h, "warnings": [], "problems": [], "engines": ac.PROJECTS["tryground"].get("engines", ac.DEFAULT_ENGINES)}])))

    def test_done_this_week_does_not_require_perplexity(self):
        h = [{"date": "2026-12-27", "engine": e, "total": 9} for e in ("Claude", "ChatGPT", "Gemini")]
        self.assertTrue(ac.done_this_week([h], "2026-12-28"))


if __name__ == "__main__":
    unittest.main()
