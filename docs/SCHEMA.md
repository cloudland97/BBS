# BBS DB 스키마

모든 구독자/설정 데이터는 `data/bbs.db` (SQLite).

## SQLite tables

열 정의: `utils/database.py` `SCHEMA`

### 구독자

| 테이블 | 내용 |
|--------|------|
| `subscribers` | 토트넘/F1 구독자 (user_id, mode, live_level = 'all'/'key' 토트넘 경기 중 알림 단계, 기본 'all', 마이그레이션 0028) |
| `market_subscribers` | 시황 구독자 |
| `ark_subscribers` | ARK 구독자 |
| `bongnews_subscribers` | 봉봉뉴스 구독자 |
| `morning_subscribers` | 아침 브리핑 (user_id, cities JSON, intl_cities JSON = 세계 도시 키 배열 — NULL이면 교토·칭다오 기본, "[]"이면 세계 섹션 없음). 마이그레이션 0025 |
| `pubg_subscribers` | PUBG 일일 DM 구독 (user_id, account_id, nickname, snapshot — 마지막으로 알린 경기 시각) |
| `treasury_subscribers` | Strategy(MSTR) BTC 공시 구독자 |
| `bluearchive_subscribers` | 블루 아카이브 이벤트 구독자 |
| `tarkov_subscribers` | 타르코프 뉴스·서버 상태 구독자. 마이그레이션 0021 |
| `epic_subscribers` | Epic Games Store 무료 게임 구독자. 마이그레이션 0022 |
| `booth_subscribers` | Booth 무료 에셋 구독자 (user_id, kind = 'all'/'char'/'world' 분류 필터, 마이그레이션 0027) |
| `kor_nt_subscribers` | 대한민국 국가대표 구독자 — `subscribers`('all'/'spurs'/'f1')와 별도라 'all'에 안 섞인다. 마이그레이션 0020 |
| `subscription_events` | 구독/해지 이벤트 로그 — 90일 자동 삭제 (`cleanup_usage_logs`) |
| `dm_alert_messages` | 🔕 반응이 붙은 알림 DM → 구독 매핑 — 30일 자동 삭제 (`cleanup_usage_logs`). 마이그레이션 0023 |
| `user_quiet_hours` | 무음 시간 (user_id PK, start_min, end_min = 자정부터 분(KST), days = `weekday()` 숫자열 "01234") — 행 없으면 꺼짐, 창 안의 DM은 `silent=True`. 마이그레이션 0024 |

### 서버/유저 설정

| 테이블 | 내용 |
|--------|------|
| `guild_settings` | 서버 채널 설정 |
| `dm_channels` | DM 채널 ID 캐시 |
| `temp_bans` | rate limiter 임시 차단 |
| `dm_failures` | DM 연속 Forbidden(403) 카운터 — 5회 연속 시 해당 유저 발송 중단, 성공 시 카운터 삭제. 구독 자체는 건드리지 않음 (`utils/delivery.py`) |

### 알림 / 로그

| 테이블 | 내용 |
|--------|------|
| `notification_state` | 모든 알림 발송 기록 (category, state_key, `created_at`) — 일자 키 카테고리(daily/ark 등)는 7일, 이벤트 키 카테고리는 180일(기동 시 + 매시 `loops/maintenance._prune_usage_logs`), `lockdown`·`treasury`·`market`·`bluearchive`·`tarkov`·`epic`·`disaster`는 프루닝 예외(영구 보존, 근거는 `utils/database._PRUNE_EXEMPT_CATEGORIES` 주석). `market`의 일자 키는 기동 시 `prune_dated_notification_keys`(2일)가 따로 정리. `ops` 카테고리는 운영 알림 dedupe 키(기동 자가진단 `restart_storm:{YYYY-MM-DD-HH}`, `missed_notice:{YYYY-MM-DD}:{label}`, 배포 표식 `deploy_at:{ISO}`, KOR 선수 한글명 누락 `kor_name_missing:{player id}`, 매시 유지보수 `loop_down:{YYYY-MM-DD}:{loop id}`, `bridge_down:{YYYY-MM-DD}`) |
| `user_dm` | 유저 DM 수신 전체 로그 (자동 응답 없음, 아카이브 용도) |
| `command_usage` | 명령어 사용 통계 — 90일 보존(`cleanup_usage_logs`) |
| `ban_strikes` | 레이트리밋 밴 이력 (48h 창) — 재범 에스컬레이션 5분→1시간→24시간 판정 근거 |
| `investor_daily` | KOSPI 투자자별 일별 순매수 (trade_date, market, retail/foreign/institutional — 주간 합산 원천). 400일 초과 행은 매시 유지보수에서 자동 삭제 |

### 루프 헬스

| 테이블 | 내용 |
|--------|------|
| `loop_health` | 루프별 마지막 실행 시각 + 누적 실행 수 |
| `loop_health_daily` | 루프별 일별 실행 수 — 90일 자동 삭제 (`cleanup_loop_health_daily`) |

### 컨텍스트 스냅샷

| 테이블 | 내용 |
|--------|------|
| `context_snapshots` | 루프 재시작 대비 베이스라인 — `utils/context_store.py`. 사용 type: `f1_alerted`(순위 베이스라인), `f1_result_sent`(레이스 결과 정정 비교용, key `{season}-R{round}`) |

## Non-DB 파일 (런타임 생성, git 제외)

| 파일 | 내용 |
|-----|------|
| `data/bongnews_latest.txt` | 봉봉뉴스 최신 헤드라인 (피드 카드용) |
| `data/kis_token.json` | KIS API 토큰 캐시 — **런타임에 읽음** |
| `data/f1_circuit_cards.json` | F1 서킷 카드 데이터 (`utils/f1db.py`) — **런타임에 읽음** |
| `data/matchcentre_gameid.json` | YinzCam gameId 지속 저장 — **런타임에 읽음** |
| `data/bot.lock` | 봇 프로세스 단일 인스턴스 락 (`utils/single_instance.py`) |
| `data/failure_alert_state.json` | 외부 API 연속 실패 스트릭 상태 (`utils/failure_alert.py`) — **런타임에 읽음**, 재시작 간 스트릭 보존 |
| `data/telegram_outbox.json` | 바로 보내지 못한 운영자 텔레그램 알림 대기열 (`utils/tg_notify.py`, 최대 50건) — **런타임에 읽음**, 1분마다 재시도 |
| `logs/watchdog.lock` | `run.bat` 감시 프로세스 단일 인스턴스 락 (중복 감시자가 서로의 봇을 죽이는 크래시 루프 방지) |

## Alembic

- 리비전 목록·내용은 `alembic/versions/`가 정본.
