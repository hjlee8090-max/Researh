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
    if problems:
        return "invalid", problems
    if verdict is not None:
        return "closed", []
    if str(entry["evaluate_after"])[:10] <= today:
        return "due", []
    return "open", []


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
    for idx, entry in enumerate(backlog):
        if not isinstance(entry, dict):
            status, problems = "invalid", ["항목이 객체가 아님"]
            entry = {}
        else:
            status, problems = classify(entry, today)
        counts[status] += 1
        items.append({
            "index": idx, "status": status, "date": entry.get("date"), "proposer": entry.get("proposer"),
            "field": str(entry.get("field") or "")[:160], "metric": entry.get("metric"),
            "metric_source": entry.get("metric_source"), "baseline": entry.get("baseline"),
            "required_samples": entry.get("required_samples"), "evaluate_after": entry.get("evaluate_after"),
            "verdict": entry.get("verdict"), "problems": problems,
        })
    out = {
        "as_of": datetime.now(KST).isoformat(timespec="seconds"),
        "ledger": "state/policy_freeze.json#backlog",
        "contract_since": MANDATE_SINCE,
        "summary": counts,
        "due": [i for i in items if i["status"] == "due"],
        "invalid": [i for i in items if i["status"] == "invalid"],
        "items": items,
        "shadow_reference": shadow_reference(),
        "rule": ("due 항목은 이번 리뷰에서 metric_source 의 현재값을 baseline 과 비교해 verdict 를 기입한다. "
                 "표본이 required_samples 에 못 미치면 inconclusive(판정일 연장은 1회). "
                 "두 번째에도 확인하지 못하면 rejected. kept 만 반영 후보이고 반영은 사용자 승인 후."),
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    print(f"hypotheses: due={counts['due']} open={counts['open']} closed={counts['closed']} "
          f"legacy={counts['legacy']} invalid={counts['invalid']}", file=sys.stderr)
    enforce = os.environ.get("HYPOTHESES_ENFORCE", "").strip().lower() in ("1", "true", "yes")
    return 1 if (enforce and counts["invalid"]) else 0


if __name__ == "__main__":
    raise SystemExit(main())
