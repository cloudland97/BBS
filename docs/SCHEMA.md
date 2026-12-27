# BBS DB 스키마

`data/bbs.db`(SQLite). 테이블과 열의 정본은 `utils/database.py` `SCHEMA`다. 여기에는 이름만으로 알 수 없는 것만 적는다.

| 테이블 | 알아둘 것 |
|--------|------|
| `subscribers` | 토트넘/F1. `mode` 'all'은 둘 다. `live_level` 'key'면 옐로카드·교체 DM 제외. `transfer_news` 0이면 이적 소식 제외 |
| `market_subscribers` | `kr_brief`·`us_brief` 0이면 한국·미국 증시 해설 제외 |
| `kor_nt_subscribers` | 대표팀은 `subscribers`의 'all'에 안 섞인다 |
| `morning_subscribers` | `intl_cities` NULL은 기본(교토·칭다오), `"[]"`은 세계 섹션 없음 |
| `booth_subscribers` | `kind` 'all'/'char'/'world' |
| `pubg_subscribers` | snapshot은 마지막으로 알린 경기 시각 |
| `user_quiet_hours` | 분은 KST 자정 기준, `days`는 `weekday()` 숫자열. 창 안의 DM은 무음으로 간다 |
| `dm_failures` | 403이 5회 연속이면 발송 중단, 주 1회 재시도. 구독은 건드리지 않는다 |
| `dm_alert_messages` | 🔕 반응이 붙은 DM → 구독. 30일 보존 |
| `notification_state` | 발송 기록. 일자 키 7일(시황은 2일), 경기 키는 킥오프 7일 뒤, 그 밖의 이벤트 키 180일 보존. 정리 예외는 `database._PRUNE_EXEMPT_CATEGORIES` |
| `context_snapshots` | F1 순위 기준값과 레이스 결과 정정 비교용 |
| `loop_health` | BBS-SCV 감시가 **모든 행**을 본다. 루프를 없애면 행도 지워야 거짓 경보가 없다 |
| `subscription_events`, `command_usage` | 90일 보존 |
| `investor_daily` | 400일 보존 |
| `user_dm` | 받은 DM 전체. 자동 삭제 없음 |

## Non-DB 파일 (git 제외)

| 파일 | 지우면 |
|-----|------|
| `data/kis_token.json`, `data/f1_circuit_cards.json`, `data/matchcentre_gameid.json` | 다시 만들어진다 |
| `data/failure_alert_state.json` | 진행 중이던 장애 집계가 초기화된다 |
| `data/telegram_outbox.json` | 아직 못 보낸 운영자 알림이 사라진다 |
| `data/bongnews_latest.txt` | 피드의 봉봉뉴스 줄이 빈다 |
| `data/bot.lock`, `logs/watchdog.lock` | 중복 실행 방지 락. 도는 중에 지우지 않는다 |
