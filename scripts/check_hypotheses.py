#!/usr/bin/env python3
"""가설 원장(state/policy_freeze.json.backlog) 점검 — 자가개선의 합격 기준을 '문구 반영'에서 '측정된 효과'로 바꾼다.

배경(2026-12-13 사용자 결정): 자가개선 루프는 교훈이 policy/prompts 에 '문구로 존재하는지'만 대조했다
(check_lessons_applied). 정책을 85번 고치는 동안 왕복은 25건이어서 어떤 수정이 효과였는지 가릴 수 없었고,
규칙은 쌓이기만 했다. 이제 규칙을 바꾸려면(정책이든 프롬프트 룰이든) 먼저 가설로 등록하고, 기한이 되면
등록해 둔 측정값으로 판정한다. 효과를 확인하지 못한 규칙은 들어가지 않는다.

원장 = state/policy_freeze.json 의 backlog (동결 중 패치 후보 등록처를 그대로 쓴다 — 새 저장소를 만들지 않는다).
2026-12-13 이후 등록 항목의 계약:
  date, proposer, field(대상: policy 경로 또는 prompts 파일·섹션), current, proposed, expected_effect,
  metric(무엇을 재는지 한 문장), metric_source(측정값이 있는 레포 내 파일 경로 — 이미 존재해야 한다),
  baseline(등록 시점 측정값), required_samples(판정에 필요한 표본), evaluate_after(YYYY-MM-DD),
  verdict(null | kept | rejected | inconclusive), [verdict_date, evidence(관측값·표본 수)], [lesson_ref], [note]
측정 수단이 없는 가설(metric_source 가 없는 파일)은 등록 불가 — 먼저 측정 수단부터 만든다.
그 이전 등록분은 구 양식(legacy)으로 표시만 한다.

상태:
  legacy  : 2026-12-13 이전 등록 + 측정 기준 없음 — 판정하려면 metric·evaluate_after 를 채운다
  invalid : 계약 위반(필수 항목 누락·metric_source 파일 없음·verdict 에 근거 없음)
  open    : 판정일 전
  due     : 판정일 도래(verdict 미기입) — 이번 정책 리뷰에서 판정
  closed  : 판정 완료

반영(2026-12-14 사용자 결정 — 승인 단계 폐지): kept 가설은 정책 리뷰가 한 번에 1건씩 자동 반영하고
(check_policy_freeze.py --apply 가 applied{date, change, metric_at_apply, post_check_after} 기록), 사후 점검일에
같은 metric 을 metric_at_apply 와 비교해 post_verdict(held | reverted)·post_verdict_date·post_evidence 를 남긴다
(--settle). 반영 상태(apply_state): queued(반영 대기) → observing → post_check_due → held | reverted.

출력: stdout JSON(+ 판정 참고용 그림자 계좌 요약), stderr 한 줄 요약.
종료코드: 기본 0(어드바이저리). HYPOTHESES_ENFORCE 가 truthy 이고 invalid 가 있으면 1.
표준 라이브러리만. 파일을 쓰지 않는다(읽기 전용).
"""
from __future__ import annotations

import json
import os
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KST = timezone(timedelta(hours=9))
LEDGER = ROOT / "state" / "policy_freeze.json"
MANDATE_SINCE = "2026-12-13"
REQUIRED = ("date", "proposer", "field", "current", "proposed", "expected_effect",
            "metric", "metric_source", "baseline", "required_samples", "evaluate_after")
VERDICTS = ("kept", "rejected", "inconclusive")
POST_VERDICTS = ("held", "reverted")


def _load(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def _is_date(s) -> bool:
    try:
        date.fromisoformat(str(s)[:10])
        return True
    except ValueError:
        return False


def classify(entry: dict, today: str) -> tuple[str, list[str]]:
    problems: list[str] = []
    registered = str(entry.get("date") or "")[:10]
    has_metric = bool(entry.get("metric")) and bool(entry.get("metric_source"))
    if registered < MANDATE_SINCE and not has_metric:
        return "legacy", ["측정 기준(metric·metric_source·baseline·evaluate_after) 없음 — 구 양식"]
    for key in REQUIRED:
        if entry.get(key) in (None, "", []):
            problems.append(f"{key} 누락")
    src = str(entry.get("metric_source") or "")
    if src and not (ROOT / src.split("#")[0].split(":")[0].strip()).exists():
        problems.append(f"metric_source 파일 없음: {src} — 측정 수단이 없는 가설은 등록할 수 없다")
    if entry.get("evaluate_after") and not _is_date(entry.get("evaluate_after")):
        problems.append("evaluate_after 는 YYYY-MM-DD")
    verdict = entry.get("verdict")
    if verdict is not None:
        if verdict not in VERDICTS:
            problems.append(f"verdict 는 {' | '.join(VERDICTS)} 또는 null")
        if not entry.get("evidence") or not _is_date(entry.get("verdict_date")):
            problems.append("verdict 에는 evidence(관측값·표본 수)와 verdict_date 필수")
    applied = entry.get("applied")
    if applied is not None:
        if verdict != "kept":
            problems.append("applied 는 verdict=kept 가설에만 — kept 가 아닌 규칙은 반영하지 않는다")
        if not isinstance(applied, dict) or not all(
                applied.get(k) for k in ("date", "change", "metric_at_apply", "post_check_after")):
            problems.append("applied 에는 date·change·metric_at_apply·post_check_after 필수")
    post = entry.get("post_verdict")
    if post is not None:
        if post not in POST_VERDICTS or not isinstance(applied, dict):
            problems.append(f"post_verdict 는 반영된 가설에만, {' | '.join(POST_VERDICTS)}")
        if not entry.get("post_evidence") or not _is_date(entry.get("post_verdict_date")):
            problems.append("post_verdict 에는 post_evidence 와 post_verdict_date 필수")
    if problems:
        return "invalid", problems
    if verdict is not None:
        return "closed", []
    if str(entry["evaluate_after"])[:10] <= today:
        return "due", []
    return "open", []


def apply_state(entry: dict, today: str) -> str | None:
    """kept 가설의 반영 단계. kept 가 아니면 None."""
    if entry.get("verdict") != "kept":
        return None
    applied = entry.get("applied")
    if not isinstance(applied, dict):
        return "queued"
    if entry.get("post_verdict") in POST_VERDICTS:
        return entry["post_verdict"]
    return "post_check_due" if str(applied.get("post_check_after") or "9999")[:10] <= today else "observing"


def shadow_reference() -> dict:
    """판정 참고값 — 그림자 계좌(동결 이후)와 라이브의 같은 기간 성과. 다시 계산하지 않고 그대로 인용한다."""
    sa = _load(ROOT / "state" / "shadow_account.json", {})
    out: dict = {"source": "state/shadow_account.json", "data_as_of": sa.get("data_as_of")}
    for name, v in (sa.get("since_freeze") or {}).items():
        if not isinstance(v, dict):
            continue
        m = v.get("metrics") or {}
        vl = v.get("vs_live") or {}
        out[name] = {
            "trading_days": m.get("trading_days"), "total_return_pct": m.get("total_return_pct"),
            "max_drawdown_pct": m.get("max_drawdown_pct"), "kospi_pct": m.get("kospi_pct"),
            "n_trades": v.get("n_trades"), "live_pct_same_period": vl.get("live_pct"),
        }
    return out


def main() -> int:
    today = datetime.now(KST).strftime("%Y-%m-%d")
    ledger = _load(LEDGER, {})
    backlog = ledger.get("backlog") if isinstance(ledger, dict) else None
    if not isinstance(backlog, list):
        print(json.dumps({"error": "state/policy_freeze.json.backlog 없음"}, ensure_ascii=False))
        return 1
    items: list[dict] = []
    counts = {"legacy": 0, "invalid": 0, "open": 0, "due": 0, "closed": 0}
    apply_counts = {"queued": 0, "observing": 0, "post_check_due": 0, "held": 0, "reverted": 0}
    for idx, entry in enumerate(backlog):
        if not isinstance(entry, dict):
            status, problems = "invalid", ["항목이 객체가 아님"]
            entry = {}
        else:
            status, problems = classify(entry, today)
        state = apply_state(entry, today) if status == "closed" else None
        if state in ("observing", "post_check_due") and (
                apply_counts["observing"] + apply_counts["post_check_due"]):
            status, state = "invalid", None
            problems = ["사후 점검 대기는 한 번에 1건 — 먼저 반영한 가설을 닫은 뒤 반영한다"]
        if state:
            apply_counts[state] += 1
        counts[status] += 1
        items.append({
            "index": idx, "status": status, "date": entry.get("date"), "proposer": entry.get("proposer"),
            "field": str(entry.get("field") or "")[:160], "metric": entry.get("metric"),
            "metric_source": entry.get("metric_source"), "baseline": entry.get("baseline"),
            "required_samples": entry.get("required_samples"), "evaluate_after": entry.get("evaluate_after"),
            "verdict": entry.get("verdict"), "apply_state": state, "applied": entry.get("applied"),
            "problems": problems,
        })
    in_flight = [i for i in items if i["apply_state"] in ("observing", "post_check_due")]
    queued = [i for i in items if i["apply_state"] == "queued"]
    out = {
        "as_of": datetime.now(KST).isoformat(timespec="seconds"),
        "ledger": "state/policy_freeze.json#backlog",
        "contract_since": MANDATE_SINCE,
        "summary": counts,
        "due": [i for i in items if i["status"] == "due"],
        "invalid": [i for i in items if i["status"] == "invalid"],
        "apply": {
            "summary": apply_counts,
            "post_check_due": [i for i in in_flight if i["apply_state"] == "post_check_due"],
            "observing": [i for i in in_flight if i["apply_state"] == "observing"],
            "apply_next": (queued[0] if queued and not in_flight else None),
            "queued": [i["index"] for i in queued],
            "rule": ("순서: (1) post_check_due 가 있으면 같은 metric 의 현재값을 applied.metric_at_apply 와 비교한다. "
                     "expected_effect 반대 방향으로 나빠졌으면 applied.change 를 반영 전으로 되돌리고 "
                     "`check_policy_freeze.py --settle reverted --evidence \"관측값·표본 수\"`, 나빠지지 않았으면 "
                     "`--settle held`. 표본이 required_samples 에 못 미치면 `--settle extend` 1회, 두 번째에도 못 미치면 "
                     "되돌린다. (2) 그 뒤 사후 점검 대기(observing·post_check_due)가 없을 때만 apply_next 1건을 "
                     "proposed 그대로 반영하고(다른 변경을 섞지 않는다) 같은 커밋에서 "
                     "`check_policy_freeze.py --apply N --change \"무엇을 바꿨는지\" --metric-at-apply \"metric 현재값\"`. "
                     "scripts 를 고쳤으면 커밋 전에 그 스크립트와 check_state_schema.py·check_trade_log_gate.py 를 실행해 "
                     "exit 0 을 확인한다. "
                     "한 번에 1건인 이유: 여러 규칙을 함께 바꾸면 어느 것의 효과인지 가릴 수 없다. "
                     "사용자 승인은 필요 없다(2026-12-14 사용자 결정)."),
        },
        "items": items,
        "shadow_reference": shadow_reference(),
        "rule": ("due 항목은 이번 리뷰에서 metric_source 의 현재값을 baseline 과 비교해 verdict 를 기입한다. "
                 "표본이 required_samples 에 못 미치면 inconclusive(판정일 연장은 1회). "
                 "두 번째에도 확인하지 못하면 rejected. kept 만 반영하며 절차는 apply.rule."),
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    print(f"hypotheses: due={counts['due']} open={counts['open']} closed={counts['closed']} "
          f"legacy={counts['legacy']} invalid={counts['invalid']} | apply queued={apply_counts['queued']} "
          f"observing={apply_counts['observing']} post_check_due={apply_counts['post_check_due']} "
          f"held={apply_counts['held']} reverted={apply_counts['reverted']}", file=sys.stderr)
    enforce = os.environ.get("HYPOTHESES_ENFORCE", "").strip().lower() in ("1", "true", "yes")
    return 1 if (enforce and counts["invalid"]) else 0


if __name__ == "__main__":
    raise SystemExit(main())
