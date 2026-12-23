# BBS Regression Verification Guide

루프·경기 알림·스크래핑처럼 라이브로만 확인되는 변경의 점검 목록. 자동 게이트(ruff·pytest·문법)는 [CLAUDE.md](../CLAUDE.md) "작업 경계·품질 게이트"와 pre-push 훅이 돌린다.

---

## Regression 체크리스트

### 수동 검증 (루프 관련 변경 시)
- [ ] 봇 재시작 후 로그에 에러 없음
- [ ] 해당 루프 첫 실행 로그 확인
- [ ] DB notification_state 중복 없음
- [ ] 실경기/실이벤트 발생 시 알림 정상 수신

### 스포츠 루프 전용 체크 (경기 전)
- [ ] 라인업: `pulselive lineup collected` 로그 확인, `matchcentre`는 폴백 시에만

한 소스가 두 기능을 먹이면 장애 반경이 곱해진다 — 대체 소스는 실측으로만 판정.

---

## 인코딩 손상 복구

한글·이모지 문자열이 깨졌으면 `git show HEAD:<path>`와 대조해 손상된 최소 범위만 git 원본으로 되돌린다. 복구 중에 문구 개선·재포맷을 섞지 않는다.

## 감사 보고 검증 기록

### 폐기된 감사 주장 (되살리지 말 것)

- dm_cache 오매핑 없음 — 키는 `str`로 일관(`utils/delivery._ensure_dm_cache`·`_sync_upsert`), 혼용돼도 miss일 뿐
- exrate 통화명 키 조회 — `utils/exchange._fetch_for_date`가 `params.get(symbol)`로 읽어 통화 자리가 밀리지 않는다
- feed_daily alert_window 추가 금지(매일 오탐) — 최초 포스트는 메시지가 삭제됐거나 V2 이전 임베드 메시지를 교체할 때만 일어난다. 루프 정지는 `check_loop_health`가 잡는다
- 0013 멱등성 테스트는 스모크로 유효 — `_STATEMENTS`를 2회 실행해 비멱등 문장은 `sqlite3.OperationalError`로 실패한다
- 중복 코드 점검(2026-12-23)에서 합치지 않기로 한 것 — `split_message` 두 벌(Discord·텔레그램은 글자 수 단위가 다름), `delivery._write_fanout_marker`(`save_json`은 잠긴 파일을 기다리며 이벤트 루프를 멈춤), 이름만 같은 `_when`·`_time_text`·`_format_kst_date`, 훅의 fail-open(고장 한 번에 모든 편집이 막힘)
- 같은 점검에서 안 본 곳 — 테스트 코드 품질, DB 마이그레이션, 화면 문구, 범위가 좁은 무로그 예외 처리, `football_data`·`market`·`morning_fetch`·`pubg_fetch`의 손으로 쓴 재시도

### 에이전트 감사 보고 판정법

- 소비자 쪽 repo까지 grep한 뒤 판정한다.
- **"놓쳤다"는 기록과 "보낼 것이 있었다"는 다르다.** 유실을 주장하기 전에 실제 데이터를 본다.
- 무음 주장은 상류 로그와 다음 주기 재시도를 확인한 뒤에 낸다.
- 테스트 공백 주장은 파일 하나가 아니라 `tests/` 전체를 grep한 뒤에 낸다 — 의도된 설계를 고정한 핀을 "공백"으로 읽으면 그 핀을 깨는 수정이 나온다.
