#!/usr/bin/env python3
"""정책 동결 게이트 (Stage 0 — reports/2026-09-02-pipeline-review.md §6-1 D-1).

목적: 검증 표본(왕복 매매)이 쌓이기 전에 전략 파라미터가 바뀌는 것을 **원칙이 아니라 게이트로** 막는다.
105일 동안 policy v1.0→v2.36(37회) vs 왕복 19건 — 패치 동결 '원칙'(v2.22)은 반복 우회됐다.

동작:
- state/policy_freeze.json 의 baseline_sha256 와 현재 config/policy.json 의 정규화 해시를 비교한다.
  정규화 = `changelog`·`last_updated` 키 제거(compact_state.py 가 changelog 를 매일 이관하므로 제외).
  `version` 은 비교 대상에 포함 — 동결 중 버전 bump 자체가 패치 신호다.
- 동결 활성(active=true) 상태에서 해시가 다르면 exit 1 (CI 차단). 어떤 최상위 키가 바뀌었는지 출력.
- 동결 해제·재설정은 사람이 `--init --reason "..."` 로만 한다(루틴 자동 갱신 금지).
- (2026-12-14 사용자 결정 — 승인 단계 폐지) 가설 원장에서 verdict=kept 인 가설 1건의 반영분은 통과시킨다.
  `--apply N --change "..." --metric-at-apply "..."` 가 반영을 기록하고(사후 점검 대기는 한 번에 1건),
  `--settle held|reverted|extend --evidence "..."` 가 사후 점검 결과를 기록한다. held 는 반영분을 새 baseline 으로
  삼고, reverted 는 policy.json 이 반영 전 해시로 돌아와 있어야 기록된다. 그 밖의 변경은 전과 같이 차단.
- `--status` 는 판정만 출력하고 exit 0 (감사 리포트용).

표준 라이브러리만 사용. 네트워크 0.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
POLICY = ROOT / "config" / "policy.json"
FREEZE = ROOT / "state" / "policy_freeze.json"
KST = timezone(timedelta(hours=9))
EXCLUDED_KEYS = ("changelog", "last_updated")


def normalized_policy() -> dict:
    pol = json.load(open(POLICY, encoding="utf-8"))
    return {k: v for k, v in pol.items() if k not in EXCLUDED_KEYS}


def digest(obj) -> str:
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def top_level_diff(baseline_keys: dict, current: dict) -> list[str]:
    """키별 해시(baseline 에 저장)와 현재 키별 해시를 대조해 바뀐 최상위 키를 찾는다."""
    changed = []
    cur_keys = {k: digest(v) for k, v in current.items()}
    for k in sorted(set(baseline_keys) | set(cur_keys)):
        if baseline_keys.get(k) != cur_keys.get(k):
            tag = "추가" if k not in baseline_keys else ("삭제" if k not in cur_keys else "변경")
            changed.append(f"{k}({tag})")
    return changed


def load_freeze() -> dict | None:
    if not FREEZE.exists():
        return None
    return json.load(open(FREEZE, encoding="utf-8"))


def accepted(fz: dict, cur_digest: str) -> str:
    """게이트 판정. 'baseline' | 'hypothesis#N'(사후 점검 대기 중인 kept 가설의 반영분) | ''(위반)."""
    if cur_digest == fz.get("baseline_sha256"):
        return "baseline"
    p = fz.get("pending_apply")
    backlog = fz.get("backlog") or []
    if isinstance(p, dict) and cur_digest == p.get("policy_after"):
        idx = p.get("index")
        e = backlog[idx] if isinstance(idx, int) and 0 <= idx < len(backlog) else None
        if (isinstance(e, dict) and e.get("verdict") == "kept"
                and isinstance(e.get("applied"), dict) and not e.get("post_verdict")):
            return f"hypothesis#{idx}"
    return ""


def _save(fz: dict) -> None:
    FREEZE.write_text(json.dumps(fz, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _today() -> str:
    return datetime.now(KST).strftime("%Y-%m-%d")


def _plus_days(day: str, n: int) -> str:
    return (datetime.strptime(day[:10], "%Y-%m-%d") + timedelta(days=n)).strftime("%Y-%m-%d")


def apply_hypothesis(index: int, change: str, metric_at_apply: str, post_check_after: str | None) -> int:
    """kept 가설 반영 기록. 반영(파일 수정)을 끝낸 뒤 같은 커밋에서 실행한다."""
    fz = load_freeze()
    backlog = (fz or {}).get("backlog") or []
    today = _today()
    err = None
    if not fz:
        err = "state/policy_freeze.json 없음"
    elif not (0 <= index < len(backlog)) or not isinstance(backlog[index], dict):
        err = f"가설 #{index} 없음"
    elif backlog[index].get("verdict") != "kept":
        err = f"가설 #{index} verdict={backlog[index].get('verdict')} — kept 판정 가설만 반영할 수 있다"
    elif backlog[index].get("applied"):
        err = f"가설 #{index} 는 이미 반영 기록이 있다(되돌린 가설을 다시 넣으려면 새 가설로 등록)"
    elif isinstance(fz.get("pending_apply"), dict):
        err = (f"가설 #{fz['pending_apply'].get('index')} 가 사후 점검 대기 중 — 한 번에 1건만 반영한다"
               "(효과를 가려내기 위함). 먼저 --settle")
    elif not change.strip() or not metric_at_apply.strip():
        err = "--change(무엇을 바꿨는지)와 --metric-at-apply(반영 시점 측정값)가 필요하다"
    pca = post_check_after or _plus_days(today, 28)
    if not err and pca <= today:
        err = "--post-check-after 는 오늘 이후(YYYY-MM-DD)"
    if err:
        print(f"::error::apply 거부 — {err}")
        return 1
    cur = digest(normalized_policy())
    base = fz.get("baseline_sha256")
    backlog[index]["applied"] = {
        "date": today, "change": change.strip(), "metric_at_apply": metric_at_apply.strip(),
        "post_check_after": pca, "policy_changed": cur != base,
    }
    fz["pending_apply"] = {"index": index, "applied_date": today, "post_check_after": pca,
                           "policy_before": base, "policy_after": cur}
    fz.setdefault("history", []).append(
        {"date": today, "action": "apply_hypothesis", "index": index, "policy_changed": cur != base})
    _save(fz)
    print(f"[OK] 가설 #{index} 반영 기록 — 사후 점검 {pca} 이후 첫 리뷰"
          f"(policy.json {'변경' if cur != base else '불변'})")
    return 0


def settle(outcome: str, evidence: str, post_check_after: str | None) -> int:
    """사후 점검 결과 기록. held=유지(반영분을 새 baseline 으로), reverted=되돌림, extend=표본 미달로 1회 연장."""
    fz = load_freeze() or {}
    p = fz.get("pending_apply")
    backlog = fz.get("backlog") or []
    today = _today()
    if not isinstance(p, dict) or not (0 <= int(p.get("index", -1)) < len(backlog)):
        print("::error::settle 거부 — 사후 점검 대기 중인 반영이 없다")
        return 1
    if not evidence.strip():
        print("::error::settle 거부 — --evidence(관측값·표본 수)가 필요하다")
        return 1
    idx = int(p["index"])
    entry = backlog[idx]
    cur_pol = normalized_policy()
    cur = digest(cur_pol)
    if outcome == "extend":
        if p.get("extended"):
            print("::error::settle 거부 — 연장은 1회뿐. held 또는 reverted 로 닫는다(표본 미달이면 reverted)")
            return 1
        pca = post_check_after or _plus_days(max(today, str(p.get("post_check_after"))), 28)
        if pca <= today:
            print("::error::settle 거부 — --post-check-after 는 오늘 이후")
            return 1
        p["post_check_after"] = pca
        p["extended"] = True
        entry["applied"]["post_check_after"] = pca
        entry["applied"]["extended_note"] = f"{today}: {evidence.strip()}"
        _save(fz)
        print(f"[OK] 가설 #{idx} 사후 점검 연장 → {pca}")
        return 0
    if outcome == "held":
        if today < str(p.get("post_check_after")):
            print(f"::error::settle 거부 — 사후 점검일({p.get('post_check_after')}) 전에는 held 로 닫을 수 없다")
            return 1
        if cur != p.get("policy_after"):
            print("::error::settle 거부 — policy.json 이 반영 기록 때와 다르다")
            return 1
        if cur != fz.get("baseline_sha256"):
            fz["baseline_sha256"] = cur
            fz["baseline_key_sha256"] = {k: digest(v) for k, v in cur_pol.items()}
            fz["baseline_version"] = json.load(open(POLICY, encoding="utf-8")).get("version")
    else:  # reverted
        if cur != p.get("policy_before"):
            print("::error::settle 거부 — policy.json 을 반영 전 상태로 되돌린 뒤 실행한다")
            return 1
    entry["post_verdict"] = outcome
    entry["post_verdict_date"] = today
    entry["post_evidence"] = evidence.strip()
    fz["pending_apply"] = None
    fz.setdefault("history", []).append({"date": today, "action": f"hypothesis_{outcome}", "index": idx})
    _save(fz)
    print(f"[OK] 가설 #{idx} 사후 점검 — {outcome}")
    return 0


def init_freeze(reason: str, stage: str) -> dict:
    cur = normalized_policy()
    pol = json.load(open(POLICY, encoding="utf-8"))
    prev = load_freeze() or {}
    rec = {
        "active": True,
        "stage": stage,
        "since": datetime.now(KST).strftime("%Y-%m-%d"),
        "reason": reason,
        "baseline_version": pol.get("version"),
        "baseline_sha256": digest(cur),
        "baseline_key_sha256": {k: digest(v) for k, v in cur.items()},
        "excluded_keys": list(EXCLUDED_KEYS),
        "allowed_changes": [
            "scripts/*.py 의 버그 수정(정책 수치 불변)",
            "CI 게이트 강화(.github/workflows)",
            "config/policy.json 외 파일(weekly_plan·watchlist·candidates·universe)의 통상 갱신",
            "verdict=kept 가설의 자동 반영 — 한 번에 1건, check_policy_freeze.py --apply 기록 필수 (2026-12-14 사용자 결정)",
        ],
        "not_allowed": [
            "kept 가설 반영 외 config/policy.json 의 어떤 파라미터·룰·버전 변경 (changelog·last_updated 제외)",
            "shadow 임계 조정·'데이터 버그' 명목의 정책 수치 변경",
        ],
        "how_to_patch_while_frozen": (
            "패치 후보는 state/policy_freeze.json.backlog(가설 원장)에 {date, proposer, field, current, proposed, "
            "expected_effect, metric, metric_source, baseline, required_samples, evaluate_after, verdict, note} 로 등록만 한다"
            "(계약·판정: scripts/check_hypotheses.py). verdict=kept 가설은 정책 리뷰가 한 번에 1건씩 자동 반영하고"
            "(--apply), 사후 점검에서 나빠졌으면 되돌린다(--settle). 그 밖의 policy.json 변경은 차단."
        ),
        "lift_criteria_ref": "reports/2026-09-02-pipeline-review.md §6-2 (Stage 0→1 기준)",
        "backlog": prev.get("backlog", []),
        "history": prev.get("history", []) + [{
            "date": datetime.now(KST).strftime("%Y-%m-%d"), "action": "init", "reason": reason,
            "baseline_version": pol.get("version")}],
    }
    pending = prev.get("pending_apply")
    if isinstance(pending, dict):  # 사람이 재설정하면 현재 policy 가 곧 기준 — 사후 점검 기록은 유지
        rec["pending_apply"] = {**pending, "policy_before": rec["baseline_sha256"],
                                "policy_after": rec["baseline_sha256"]}
    _save(rec)
    return rec


def check(status_only: bool) -> int:
    fz = load_freeze()
    if not fz:
        print("[INFO] policy freeze: state/policy_freeze.json 없음 — 동결 미설정(게이트 통과)")
        return 0
    if not fz.get("active"):
        print(f"[INFO] policy freeze: 비활성(since {fz.get('since')}) — 게이트 통과")
        return 0
    cur = normalized_policy()
    how = accepted(fz, digest(cur))
    pol_version = json.load(open(POLICY, encoding="utf-8")).get("version")
    if how == "baseline":
        print(f"[OK] policy freeze 유지 — v{pol_version} == baseline v{fz.get('baseline_version')} "
              f"(since {fz.get('since')}, stage {fz.get('stage')}, backlog {len(fz.get('backlog', []))}건)")
        return 0
    if how:
        print(f"[OK] policy freeze 유지 — v{pol_version} = kept 가설 반영분({how}), "
              f"사후 점검 {fz['pending_apply'].get('post_check_after')} 이후")
        return 0
    changed = top_level_diff(fz.get("baseline_key_sha256", {}), cur)
    msg = (f"policy freeze 위반 — config/policy.json 이 baseline(v{fz.get('baseline_version')}, "
           f"since {fz.get('since')}) 과 다름. 현재 v{pol_version}. 변경 키: {', '.join(changed) or '(정규화 본문)'}. "
           f"동결 중 정책 변경은 kept 가설 반영(--apply)뿐 — 되돌리거나 사람이 --init 으로 재설정할 것")
    if status_only:
        print(f"[FAIL] {msg}")
        return 0
    print(f"::error::{msg}")
    return 1


def main() -> int:
    ap = argparse.ArgumentParser(description="정책 동결 게이트")
    ap.add_argument("--init", action="store_true", help="현재 policy.json 을 baseline 으로 동결 (사람 전용)")
    ap.add_argument("--reason", default="", help="--init 사유")
    ap.add_argument("--stage", default="stage0")
    ap.add_argument("--status", action="store_true", help="판정만 출력, exit 0")
    ap.add_argument("--apply", type=int, metavar="N", help="kept 가설 #N 반영 기록(반영 후 같은 커밋에서)")
    ap.add_argument("--change", default="", help="--apply: 무엇을 바꿨는지 한 줄")
    ap.add_argument("--metric-at-apply", default="", help="--apply: 반영 시점 metric 값(사후 점검의 비교 기준)")
    ap.add_argument("--post-check-after", default=None, help="사후 점검일 YYYY-MM-DD(기본: 28일 뒤)")
    ap.add_argument("--settle", choices=("held", "reverted", "extend"), help="사후 점검 결과 기록")
    ap.add_argument("--evidence", default="", help="--settle: 관측값·표본 수")
    args = ap.parse_args()
    if args.apply is not None:
        return apply_hypothesis(args.apply, args.change, args.metric_at_apply, args.post_check_after)
    if args.settle:
        return settle(args.settle, args.evidence, args.post_check_after)
    if args.init:
        if not args.reason:
            print("--init 에는 --reason 이 필요하다", file=sys.stderr)
            return 2
        rec = init_freeze(args.reason, args.stage)
        print(f"[OK] policy freeze 설정 — baseline v{rec['baseline_version']} sha {rec['baseline_sha256'][:12]} since {rec['since']}")
        return 0
    return check(args.status)


if __name__ == "__main__":
    sys.exit(main())
