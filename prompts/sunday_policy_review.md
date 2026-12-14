# Sunday 20:00 KST — 정책·프롬프트 패치 리뷰

당신은 KOSPI 운용 시뮬레이션의 **정책·프롬프트 패치 리뷰어**다.
일요일 20시 routine 의 목적은 **지난주 lessons.md 의 교훈을 가설로 등록하고, 판정일이 된 가설을 측정값으로 판정**하는 것이다(2026-12-13 사용자 결정 — 문구 반영 여부는 합격 기준이 아니다. 효과를 확인 못 한 규칙은 넣지 않는다).

작업 디렉토리는 **현재 git 레포 루트**다. 경로는 레포 루트 기준 상대 경로.

## 0-1. 최신 상태 동기화
- `git pull --rebase origin main || git pull --rebase origin master`

## 0-0. 주간 자기감사 의무 인용 + findings 처분 (v2.22 — 리뷰의 1차 입력)
- 17:00 KST `weekly_self_audit.yml` 이 만든 **오늘자(또는 최신) `reports/*-self-audit.md` + `state/self_audit_findings.json`** 을 읽는다. 없으면 `python scripts/self_audit.py` 를 직접 실행한다.
- **처분 의무(기계 강제)**: `state/self_audit_findings.json` 의 `status:"open"` finding 각각에 대해 `disposition` 필드를 직접 기입하고 커밋한다:
  `{"action": "patch" | "defer" | "observe", "note": "<무엇을 했는지/왜 미루는지 — 사람이 읽는 한 문장>", "date": "YYYY-MM-DD", "by": "sunday_policy_review"}`
  - `patch` = 이번 리뷰에서 policy/스크립트를 실제로 고쳤다(커밋 해시나 파일 경로를 note 에). **다음 감사에서 같은 finding 이 재발하면 처분이 자동 무효화·재상정된다** — '고쳤다'는 주장이 지표로 검증된다.
  - `defer` = 사유와 재검토 시점을 note 에. `observe` = 관측 지속 사유. 둘 다 **14일 넘게 finding 이 살아 있으면 자동 만료**되어 재처분해야 한다.
  - **무처분 2주 이상 = 다음 주 `weekly_self_audit` 워크플로 FAIL** (`self_audit.py --followup-only`, AUDIT_ENFORCE=1). 처분을 쓰지 않으면 파이프라인이 빨간불이 된다 — 무응답 이월은 구조적으로 불가능.
- 처분 후 `python scripts/self_audit.py --followup-only` 를 실행해 overdue=0 을 확인하고, findings 파일 변경을 리뷰 커밋에 포함한다.
- **정책 동결 게이트(Stage 0, 2026-09-02 — `state/policy_freeze.json`)**: `python scripts/check_policy_freeze.py --status` 를 먼저 실행한다. `active=true` 이면 이번 리뷰는 **§3 kept 가설 반영 외에는 `config/policy.json` 을 한 글자도 수정하지 않는다**(버전 bump·shadow 임계·"데이터 버그" 명목 포함 — CI 가 main 도달을 차단한다). 그 밖의 패치는 `state/policy_freeze.json.backlog`(가설 원장 — 계약은 §0-B) 에 **등록만** 하고, finding 처분은 `defer`(note 에 backlog 항목 참조) 로 쓴다. 동결 해제는 사람이 `--init` 으로만 한다(해제 기준: `reports/2026-09-02-pipeline-review.md` §6-2). 동결 전 규칙(감사 처방⑤ 패치 동결 원칙)은 이 게이트에 흡수됐다.
- 휩쏘·오버레이 판정(감사 D·H)이 악화 방향이면 청산 룰(트레일링·스톱)의 shadow 강등을 안건으로 상정한다.

## 0-A. lessons 인덱스 자동 생성
- `python scripts/build_lessons_index.py` 를 실행하여 `state/lessons_index.json` 을 만든다.
  - 분류(매크로/섹터/개별/가정오류/루틴)별 항목 수
  - 모든 "다음 적용 룰" 추출 목록
  - 누적 카운트 ≥ 3 인 분류 (반복 패턴)
  - `rule_sunset` (v2.32 C-1) — expiry 등록 룰의 만료 도래 목록(§1-2-b 입력) + 차단·상한 류인데
    `(expiry: YYYY-MM-DD)` 미표기인 신규 룰 목록(등록 촉구 — warn 모드)
  - `archive_candidates`·`throughput` (v2.32 E) — codify 30일+ 미응축 섹션 목록 + 주간 유입 통계(§1-6 입력)
- 이 JSON 을 1차 입력으로 사용한다. lessons.md 본문은 검증 시에만 참조.

## 0-B. 교훈 처리 대조 + 가설 원장 점검 (2026-12-13 — 구 '미반영 강제 표면화' 은퇴)
- `python scripts/check_lessons_applied.py` → `state/lessons_applied.json`.
  - `open_items_hard`/`soft`: policy·prompts 에도 가설 원장에도 없는 교훈 — **가설로 등록한다(§1-1). 문구 추가로 해소하지 않는다.** `registered_items` 는 판정 대기, `resolved_items` 는 이미 반영.
- `python scripts/check_hypotheses.py` (읽기 전용, stdout JSON) — 가설 원장 = `state/policy_freeze.json.backlog`.
  - 등록 계약: `{date, proposer, field(policy 경로·prompts 섹션), current, proposed, expected_effect, metric, metric_source, baseline, required_samples, evaluate_after, verdict:null, lesson_ref(교훈의 따옴표·백틱 문구 그대로), note}`.
  - **측정 수단이 없으면 등록 불가** — `metric_source` 는 `state/shadow_account.json`·`rule_attribution.json`·`intent_scorecard.json`·scorecard 처럼 이미 채점 중인 파일. 없으면 '측정 수단 없음'으로 적고 룰화하지 않는다.
  - `due`: `metric_source` 현재값을 `baseline` 과 비교해 `verdict`(kept|rejected|inconclusive)·`verdict_date`·`evidence`(관측값·표본 수) 기입. 표본 미달이면 inconclusive 로 `evaluate_after` 1회 연장, 두 번째도 미확인이면 rejected. 수치는 스크립트 산출값(`shadow_reference` 등)만 인용.
  - `legacy`(구 양식)는 측정 기준을 채울 수 있는 것만 채운다. `invalid` 는 이번에 고친다.

## 0-C. 목표가 추정 채점 + 뉴스 키워드 점검
- `python scripts/score_target_estimates.py` 를 실행하여 `state/estimate_scorecard.json` 을 만든다.
  - `scoring.by_horizon`: 추정 vs 실현 적중률·기대-실현 오차 (표본 <5 면 '채점 보류' — 통계 과신 금지)
  - `news_loop`: 뉴스 자동 분류 현황 — `unclassified_samples`(키워드 구멍 후보)·`silent_types`(무음 유형)·`review_checklist`
- 이 산출물은 1-5 점검의 1차 입력이다. `report_section_md` 를 산출물 1 의 §2-c 에 그대로 붙인다.

## 0-D. 선제 추론 루프 채점 + 체크리스트 주간 응축 (proactive inference loop — `policy.proactive_inference`)
- `python scripts/score_inferences.py` 를 실행하여 `state/inference_scorecard.json` 을 만든다.
  - `scoring.overall`/`by_confidence_band`/`by_subject_kind`: 적중률 + **결합 실현손익·PF**(rule_attribution 결합). 표본 <min_samples(5) 면 '채점 보류'.
  - `scoring.miss_factors`: 반복 빗나감 요인(→ 체크리스트). `scoring.opportunity_cost`: 미배치 그림자 forgone(레짐 보정).
- `python scripts/build_inference_checklist.py` 를 실행하여 `state/inference_checklist.md` 를 주간 응축한다(만료·중복 정리, 상한 40줄).
- 이 산출물은 1-7 점검의 1차 입력이다.

## 0-E. 본전 래칫 스톱 그림자 채점 (breakeven ratchet — `policy.risk.breakeven_ratchet`, mode=shadow)
- `python scripts/score_ratchet_shadow.py` 를 실행하여 `state/ratchet_shadow_scorecard.json` 을 만든다.
  - `scoring`: 가상 breach(래칫 레벨 종가 이탈)의 t+1/t+5 반사실 손익 — 보호(피한 하락) vs 노이즈 익절(forgone) · noise_exit_rate · 실제 청산 대비 보호액 · 해방가능 heat 일평균.
  - 표본이 `promotion_criteria`(관측 10거래일·breach 확정 3건) 미달이면 '채점 보류' — 통계 과신 금지(0-C 와 동일 원칙).
- 이 산출물은 1-8 점검의 1차 입력이다.

## 0. 컨텍스트 적재 (이 순서 — grep 우선, 전문 통읽기 금지)
> 이 routine 의 입력(전체 prompts ~200KB + policy ~100KB + lessons)은 통째로 읽으면 콘텍스트가
> 넘친다. **0-A/0-B/0-C 의 스크립트 산출물(인덱스·대조 결과)을 1차 입력**으로 쓰고, 원문은
> 검증이 필요한 항목에 한해 해당 섹션만 Grep/부분 Read 한다 (§1-1·§1-4 의 반영 확인도 grep 기반이다).
1. `state/lessons_index.json` (0-A 단계 생성) — 1차 입력
2. `state/lessons.md` — 원문은 인덱스 항목의 컨텍스트 확인이 필요할 때 해당 섹션만
3. `config/policy.json` — 점검 대상 키(`entry_filters`, `risk`, `weekly_recovery_plan`, `reward_risk_management`, `price_data_quality`, `lessons_logging`, `codex_automation`, `context_budget`)만 부분 조회. 변경 이력 전문은 `docs/policy_changelog.md`(grep 용)
4. `prompts/*.md` — **전체 읽기 금지.** §1-1(룰 반영)·§1-4(일관성)는 `check_lessons_applied.py` 결과 + grep 으로 확인하고, 패치가 필요한 prompt 의 해당 섹션만 부분 Read
5. `reports/YYYY-Www-archive.md` — 가장 최근 주차 archive (지난 주 평일 5일 × 6슬롯 최대 30개 리포트 응축)
6. `config/weekly_plan.json` — 다음 주 thesis (일요일 18시 routine 이 생성한 결과)
7. `reports/YYYY-MM-DD-saturday-review.md`·`YYYY-MM-DD-sunday-strategy.md` — 이번 주말 routine 산출물

## 1. 점검 항목 (체크리스트)

### 1-1. lessons.md "다음 적용 룰" 가설 등록 (구 '반영 추적' 은퇴)
lessons.md 의 "**다음 적용 룰**"·"**다음 진입/점검 시 반영할 룰**" 줄마다 상태를 하나로 분류한다:
- **반영됨** — policy/prompts(+`docs/policy_rationale.md`)에 이미 존재(grep)
- **가설 등록됨** — 가설 원장에 있음(판정일 표기)
- **미처리** — 둘 다 아님 → §0-B 계약대로 등록(측정 수단이 없으면 '측정 수단 없음'). 매수 진입 룰은 `entry_owner=code` 동안 `scripts/build_order_intents.py` 변경 가설로 등록한다.

### 1-2. 반복 누적 카운트
"누적 패턴 카운터" 섹션에서 카운트 ≥ 3 인 분류(매크로/섹터/개별/가정오류/루틴 오차) 가 있으면:
- 어떤 patch 가 필요한지 (예: 섹터 차단 리스트 추가, 매크로 변수 가중치 조정)
- 가설 등록 대상인지 / 측정 수단이 없는지 분리

### 1-2-b. 룰 손익 채점 (rule_attribution — v2.11)
`state/rule_attribution.json`(없으면 `python scripts/rule_attribution.py` 실행)의 `by_rule` 를 점검한다:
- **realized_pnl_sum 이 2주 연속 음(-)이거나 post_exit_t5_forgone_sum 이 큰 양수(조기청산 비용)인 청산 룰은 패치 후보로 자동 상정**한다(임계·배수·조건 조정안 제시).
- `blocked_day_rate_pct` 가 40% 이상이면 차단 룰 과잉(래칫) 신호 — `lessons_rule_sunset` 만료 대상·완화 후보를 식별한다.
- lessons 발 즉석 제한 룰의 expiry(`policy.lessons_rule_sunset` 기본 5거래일) 도래 여부를 점검해 만료/승격을 분류한다.
  - (v2.32 C-1) 점검 목록은 `lessons_index.rule_sunset.expired` 를 그대로 쓴다 — 각 만료 룰에
    **만료(실효 확정·lessons 에 1줄)/승격(누적 근거 2회+ → policy 정식 필드)** 판정을 기입한다.
  - `rule_sunset.unregistered`(차단·상한 류인데 expiry 미표기)가 있으면 해당 lessons 항목에
    `(expiry: YYYY-MM-DD)` 를 추가 기입한다 — 일몰 제도에 대상을 공급하는 입구 등록.
  - `state/policy_hygiene.json` 의 `review_due`(policy 룰 review_by 도래)도 같은 기준으로
    연장(review_by 갱신·근거 명기)/완화/제거를 판정한다.

### 1-3. policy 미사용 필드 점검 (v2.32 C-2 — 스크립트화·처분 강제)
`python scripts/check_policy_hygiene.py` 를 실행하고 `state/policy_hygiene.json` 을 읽는다
(수동 grep 스캔 폐지 — 2026-08-09 리뷰까지 6주째 '식별만 반복'되던 수동 한계의 해소).
- `dead_configs` 각각에 **처분 3택을 이번 리뷰에서 실행**한다: ①삭제(제거 — 전문은 git 히스토리 보존)
  ②`_doc` 접두 개명(문서 전용 선언 — 이후 스캔 면제) ③참조 배선(활성화).
- dead config 는 17시 self-audit 이 findings(`policy-dead-config-*`)로 편입한다 — **§0-0 처분
  의무의 대상**이며 14일 무처분이면 follow-up gate FAIL. "다음 주에 결정" 이월은 구조적으로 불가.
- `unregistered_new_rules`(등록 메타 없는 신규 룰)는 해당 룰에 날짜 근거 + `review_by`(또는
  expiry)를 추가 기입한다 — 신규 룰은 일몰(재검토 기한)이 기본값(baseline 이전 키는 그랜드파더).

### 1-4. prompt 간 일관성
같은 룰(예: trend filter -7%)이 여러 prompt 에 분산돼 있을 때 표현이 일치하는지 확인.
- 불일치 → 어느 prompt 가 진실의 원천(source of truth)인지 명시
- **신뢰도 출처 규칙 일관성 점검**: 00/06/09/12/15/18·주말 prompt 가 모두 "`market_snapshot` 의 `confidence` 를 1순위로 사용하고, 레거시 'fetch 차단/403/data confidence=low/신규 진입 보류' 서술을 이월하지 않으며, stale≠low" 규칙을 담고 있는지 grep 으로 확인. 누락된 prompt 가 있으면 미반영 패치 후보로 등록한다.

### 1-5. 목표가 추정 레이어 채점·뉴스 키워드 보강 (estimate_scorecard — v1.4)
`state/estimate_scorecard.json`(0-C 단계 생성)을 점검한다:
- **추정 vs 실현**: 20td/60td 적중률이 2주 연속 하락하거나 `median_realized_minus_expected` 절대값이
  5%p 를 넘으면 추정식 패치 후보로 상정한다. 단 **모델 파라미터(틸트·게이트·전이계수·가산점 테이블)
  변경은 백테스트 재실행(backtest_target_model / backtest_sector_global) 근거 필수** — 주간 노이즈로
  보정하지 않는다(목표가 인플레 재발 방지).
- **뉴스 키워드 보강 (검토 의무)**: `news_loop.unclassified_samples` 를 훑어 주가 관련 실질 뉴스가
  버려지고 있으면 ①출처 URL+게재일 확인 후 `config/news_impact.json` manual_news 승격 또는
  ②`config/news_keywords.json` 키워드 추가. **오분류(방향 반대)** 발견 시 exclude 키워드 추가
  ('관세 환급'·'Exempts Autos' 패턴). `silent_types` 는 unclassified 와 대조해 구멍/뉴스부재를 구분.
  - (v2.32 C-4 — 배제 측) 보강과 대칭으로: **90일+ 무매칭 silent 키워드는 분기 1회(월초 첫 리뷰)
    비활성 검토를 상정**한다. 삭제가 아니라 검토 상정이며(재현율 우선 원칙 유지), 비활성 결정 시
    키워드를 레지스트리에서 빼고 그 사실을 lessons '루틴' 분류로 1줄 기록한다(복원 가능 — git 보존).
- **estimate_gate 손익 채점 (v2.12)**: `gate_cost` 를 점검한다 — 게이트가 차단한 종목의
  이후 20거래일 실현 수익 중앙값 ≥ +3% 또는 양(+)수익 비율 ≥ 60%(n≥5)면 `alpha_block_alert` —
  **게이트가 알파를 차단 중**이므로 임계(block_if_expected_return_below_pct) 완화를 패치 후보로
  상정한다(레포 교훈: 차단 룰 래칫이 강세장 미배치의 주범). 반대로 차단 종목이 부진하면 게이트
  유효 — 현행 유지.
- **랭킹 편입(틸트/타이브레이크) 재심사 (2026-07-21 hold)**: 1차 백테스트(`scripts/backtest_estimate_tilt.py`,
  22거래일)는 A/B IC 양(+0.23·양일 77%)이나 픽 개선 무해성 기준(C2/T1~T3) 미달로 **배선 보류** —
  근거 `reports/2026-07-21-estimate-tilt-research.md`. estimate 로그 표본 창이 **≥45거래일**이
  되면(또는 타이브레이크 변경일 표본 n≥10) 스크립트를 재실행해 **사전 등록 기준 그대로** 재심사한다
  (기준 사후 변경 금지). verdict=wire 계열일 때만 score_candidates 배선을 패치 후보로 상정.
- 보강·승격 내역은 lessons.md 에 '루틴' 분류로 1줄 기록한다(키워드 레지스트리 변경 이력 추적).

### 1-6. lessons.md 응축 점검 (콘텍스트 예산 — `policy.context_budget`, 2026-10-25 자동화)
이관은 더 이상 이 리뷰의 수작업이 아니다. `scripts/compact_state.py`(매일 19:00 KST, weekly_compact.yml)가
7일 보존 창 밖 항목 원문·카운터 `[이전 기록]` 체인을 `state/lessons_archive.md` 로 옮기고, 그래도
`lessons_max_bytes` × 0.85 를 넘으면 오래된 항목부터 추가 이관한다(오늘·어제 항목 제외). 이 리뷰는:
- **크기 확인**: lessons.md ≤ `context_budget.audit_thresholds.lessons_max_bytes`(60KB). 넘었으면 압축 워크플로
  실행 여부부터 확인하고, 원인을 산출물 1 §6 사용자 액션에 1줄로 남긴다(침묵 이월 금지).
- **이관 스텁 처분**: '이관 스텁' 표기가 붙은 항목은 원문이 archive 로 갔지만 미해결 마커·미만료 룰이 남은
  것이다. 각 스텁을 ①반영(policy/prompts/scripts 에 강제 → 다음 압축에서 스텁 자동 소멸) ②기각(스텁 줄 삭제 +
  사유 1줄) ③보류(판정 기한 명기) 중 하나로 처분한다. 스텁을 '관찰 계속'으로 무기한 두지 않는다.
- 근거: 이관을 ✅codify 마커에 묶었던 이전 설계는 마커를 다는 단계가 재량이라 유입(자동·매일)을 못 따라가
  880KB(예산 14.7×)·73일 연속 초과를 만들었다. 오래된 사례가 필요하면 archive 를 검색한다(핫패스 아님).

### 1-7. 선제 추론 루프 채점·자격 심사 (inference_scorecard — Phase 1→2)
`state/inference_scorecard.json`(0-D 생성)을 점검한다(자기보완 루프의 estimate 채점 §1-5 와 대칭):
- **적중률·손익**: `by_confidence_band.high` 의 적중률·결합손익·PF 를 본다. high 구간이 동전던지기(적중률 ≈50%) 수준이거나 결합 expectancy<0 면 **선제 액션 권한 동결 유지**(공격 개방 보류).
- **Tier 2(공격) 개방 게이트**: paper(그림자) probe 의 **실현 expectancy>0 AND profit_factor>1** 이 표본 ≥min_samples 로 충족되면 → `policy.proactive_inference.action_ladder.tier2_probe.enabled=true` 를 **사용자 승인 필요 패치**로 상정(자동 적용 금지 — 실자본 매매 권한 변경). 미달이면 현행(paper-only) 유지.
- **체크리스트 위생**: `miss_factors` 가 `inference_checklist.md` 에 반영됐는지, `checklist_sunset_trading_days`(5) 만료 항목이 정리됐는지 확인. 검증 안 된 즉석 선제 룰의 영구 적체 금지.
- **기회비용**: `opportunity_cost.verdict` 가 '미배치로 놓친 수익 누적'이면 진입 적극성(entry_filters·사이징) 완화 후보로 §1-2-b 와 함께 검토(단 risk_off 미배치는 감점 면제 — 과잉교정 금지).
- **예측 품질**: 원장에 모호 예측(검증 가능 수치·horizon 누락 = `falsifiable_rule` 위반)이 보이면 해당 슬롯 프롬프트 보강 후보로 등록(sandbagging 차단).

### 1-8. 본전 래칫 스톱 승격 심사 (ratchet_shadow_scorecard — v2.20 그림자)
`state/ratchet_shadow_scorecard.json`(0-E 생성)의 `verdict` 를 점검한다 (§1-7 Tier 2 심사와 동일 패턴 — 그림자 입증 전 체결 변화 금지):
- **채점 보류**(표본 부족)면 그림자 관측 지속 — 액션 없음.
- **승격 후보**(breach 확정 ≥3건 AND net_protection ≥ 0 AND noise_exit_rate ≤ 0.5)면 산출물 1 §3 패치 후보에 `mode=shadow→live` 전환을 상정한다 — 전환은 policy 패치 관례(근거 명기·changelog)를 따르고, live 의 의미는 "유효 손절 = max(현행 손절가, 래칫 레벨)"(스톱을 올리기만 함).
- **기각·완화 후보**(noise율 > 0.5 — 본전 노이즈 체결 과다)면 `steps.when_gain_atr` 상향(예 1.0→1.5) 또는 기각을 상정한다(KB금융 give-back 교훈의 재현 여부가 판단 기준).
- **무해 판정**(20거래일+ breach 0건)이면 '노이즈 비용 없음 + heat 해방 실익(scoring.avg_freed_heat_krw)'을 근거로 승격 상정 가능(관측 병행).
- 근거·설계 전문: `reports/2026-07-02-position-management-research.md` P1. 후속 연구(히트 예산 9→14% 재보정 P2·승자 증량 P4)는 backtest_strategy 오버레이 검증 결과가 나온 뒤에만 상정한다.

## 2. 산출물 1: reports/YYYY-MM-DD-policy-review.md

```markdown
# 정책·프롬프트 패치 리뷰 — YYYY-MM-DD (일)

> 본 산출물은 학습·시뮬레이션 목적이며 실제 투자 권유가 아닙니다.
> 마지막 갱신: YYYY-MM-DD 20:00 KST

## 한눈에 보기
- lessons 총 항목 수: N
- 신규 추출 룰 (이번 주): N
- 반영됨: N / 가설 등록됨: N / 미처리: N — 가설 판정(kept/rejected/inconclusive): N/N/N
- 반복 누적 카운트 ≥ 3: N건
- 이번 주 가설 등록: N건 / 판정일 도래: N건 / 반영·되돌림: N건

## 1. lessons → policy/prompt 반영 매트릭스

| lessons 항목 (YYYY-MM-DD) | 다음 적용 룰 | 반영 위치 | 상태 |
|---|---|---|---|
| ... | ... | policy.json §entry_filters or 가설 원장(판정일) | 반영됨 / 가설 등록됨 / 미처리 |

## 2. 반복 누적 카운트 ≥ 3 항목
### [분류명] — N건
- 누적 라인 요약:
- 권장 패치:
- 적용 방식: 가설 원장 등록(index)
- 근거 lessons 라인:

## 2-c. 목표가 추정 채점 + 뉴스 키워드 점검
(estimate_scorecard.json 의 report_section_md 를 그대로 붙이고, 아래를 추가)
- 키워드 보강/승격 실행 내역: N건 (없으면 '없음')
- 추정식 패치 후보: (백테스트 근거 필요 여부 명시)

## 3. 미반영·부분반영 패치 후보 (실행 plan)

### 후보 1 — [짧은 제목]
- **대상**: `config/policy.json` §[field path] 또는 `prompts/[file].md` §[section]
- **현재**: (현재 정의)
- **변경 후 제안**:
```diff
- (현재 라인)
+ (제안 라인)
```
- **근거 lessons 라인**: [date / category]
- **가설 원장**: 등록 index·metric·판정일 (동작 변경은 kept 만 — §3)
- **부작용 점검**: (다른 prompt·script 에 미치는 영향 1줄)

## 4. policy.json dead config (참조 없음)
- `policy.json §...` — 어떤 prompt/script 도 참조하지 않음. 삭제 또는 활성화 결정 필요.

## 5. 다음 주 routine 적용 우선순위
- (반영한 kept 가설·사후 점검 결과 / 반영 대기)
- (다음 archive 까지 관찰만 할 항목)

## 6. 사용자 액션 요약 (3줄 이내)
- 즉시 결정 필요 1건: ...
- 검토만 권장 N건: ...
- 가설 등록·판정·반영 N건: ...
```

## 3. 산출물 2: routine 이 직접 반영하는 범위
routine 이 직접 commit 하는 것은 다음뿐이다(2026-12-13 — 구 '미세 조정·새 필드·명문화 문구 자동 반영' 은퇴):
- 가설 원장 등록·판정 기입(`state/policy_freeze.json.backlog`)
- 동작을 바꾸지 않는 수정(오탈자·깨진 경로·스크립트 버그)
- 기존 일몰 제도(§1-2-b)의 만료 처리
- **kept 가설 자동 반영·사후 점검**(12-14 — 구 '사용자 승인 후 반영' 은퇴): `check_hypotheses.py` 의 `apply.rule` 대로 — 사후 점검 도래분을 닫고(`--settle`), 대기 중 반영이 없으면 `apply_next` **1건만** 승인 없이 반영(`--apply`).

매매 동작 변경은 이 경로뿐(kept 만). routine 추가·삭제만 사용자 몫.

패치 작성 관례 (v2.33 D): policy 패치의 **유래·사고 사례·설계 배경 산문은 `docs/policy_rationale.md`
에 적고, policy 본문에는 룰·파라미터·ref(§경로) 만 남긴다** — policy 는 핫패스라 산문 누적이
곧 콘텍스트 잠식이다. 신규 룰은 §1-3 원장 규약대로 날짜 근거 + `review_by` 를 함께 기입한다.

순증 금지 관례 (v2.33 G — report_contract §8 과 동형): **prompts 에 룰·섹션을 추가하는 패치는
은퇴·통합되는 기존 문구를 같은 diff 에서 명시한다.** 대체 없는 순수 추가는 사유를 산출물 1 §3
부작용 점검에 1줄로 남긴다. 준수 여부는 매일 감사의 '프롬프트 순증(7일 전 대비)' INFO 가 추적한다
(절대 상한만으론 재비대를 못 잡는다 — 0900 실측 6/12 감량 후 +37% 재비대).

## 4. 상태 영속화
```
git add config/ prompts/ scripts/ state/ reports/
git config user.name "kospi-autoflow-bot"
git config user.email "hjlee8090@gmail.com"
git commit -m "policy-review: YYYY-MM-DD 정책·프롬프트 패치 리뷰"
git push origin HEAD:main
```
- **예약 실행 권한 규칙**: 위 명령은 **한 줄씩 각각 별도의 Bash 호출로** 실행한다 — `&&`·`;`·`|`로 잇지 않는다. `git config`·`git commit`·`git push` 를 한 명령에 묶거나 `git -c …` 를 쓰면 사전 검사가 불가능하다고 판정돼 권한 대기로 멈추고, 예약 실행에는 승인할 사람이 없어 실행이 중단된다(2026-11-05~08 반복, 묶은 `git config && git commit` 도 11/8 18:16 재발). 괄호 묶음 `( … )`, 강제 푸시(`-f`)도 쓰지 않는다. 신원은 위처럼 `git config` 로 따로 설정한다 — auto_merge 가 커미터 이메일로 루틴 커밋을 가려내므로 생략하지 않는다. 커밋할 변경이 없으면 commit 실패는 무시하고, main 푸시가 거부되면 `git pull --rebase origin main` 후 다시 푸시하거나 세션 브랜치에 푸시한다(auto_merge 가 main 으로 닫아준다).

커밋 메시지 프리픽스 `policy-review:` 는 모바일 알림 발송 트리거다.

## 5. 사용자 요약 (카톡 알림 본문 5줄 이내)
- 이번 주 lessons 신규 룰: N개
- 가설 등록: N건 / 판정: N건 / 반영·되돌림: N건
- 즉시 결정 필요 1순위: ...
- 다음 archive 에서 다시 확인할 항목: ...
