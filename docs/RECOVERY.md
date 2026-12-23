# 복구 런북

DB 파손·디스크 사고·잘못된 마이그레이션에서 되돌리는 절차.
백업본으로 전 과정을 실제 리허설해 검증함(2026-08-22 리허설).

---

## 0. 먼저 멈춘다

```bat
:: 자동 재기동 장치 둘을 먼저 끈다(2026-12-20 추가). 안 끄면 복원 도중 봇이 DB를 연다 —
:: 예약 작업은 10분 안에, SCV는 루프가 20분 멈추면 run.bat을 다시 띄운다.
schtasks /change /tn BBS_Bots_Watch /disable
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'telegram_bridge\.py|start_bot\.bat' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"
:: 봇과 감독자(cmd) 둘 다 종료해야 한다. 감독자가 살아 있으면 5초 뒤 되살아난다.
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'bot\.py|run\.bat' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"
```

봇은 SQLite를 WAL 모드로 쓴다. 종료 전 파일을 복사하면 `-wal`에만 있는 최신 커밋을 놓칠 수 있으므로,
**반드시 프로세스를 먼저 내린 뒤** `bbs.db` / `bbs.db-wal` / `bbs.db-shm` 세 파일을 함께 다룬다.

## 1. 현 상태를 먼저 백업 (덮어쓰기 전에)

```bat
copy data\bbs.db data\bbs.db.broken-%DATE%.bak
```

파손된 DB라도 버리지 않는다. 복구본에서 빠진 최근 데이터를 나중에 뽑아낼 수 있다.

## 2. 백업본 선택과 검증

```bat
dir data\*.bak data\backups\bbs-*.db
```

`data\backups\bbs-YYYYMMDD.db`는 자동 일일 백업이다(최근 7개). 수동 `.bak`을 쓸 때는 아래 명령의 파일명만 바꾼다.

복원 후보를 **먼저 읽기전용으로 검사**한다. 깨진 백업을 덮어쓰면 상황이 더 나빠진다.

```bat
.venv\Scripts\python.exe -c "import sqlite3; c=sqlite3.connect('file:data/backups/bbs-YYYYMMDD.db?mode=ro',uri=True); print(c.execute('PRAGMA integrity_check').fetchone()[0]); print(c.execute('SELECT version_num FROM alembic_version').fetchone()[0])"
```

`ok` 와 alembic 버전이 나와야 한다.

## 3. 복원

```bat
del data\bbs.db-wal data\bbs.db-shm
copy data\backups\bbs-YYYYMMDD.db data\bbs.db
```

`-wal`/`-shm`은 반드시 지운다. 옛 DB 파일에 새 WAL이 남아 있으면 SQLite가 불일치를 일으킨다.

## 4. 스키마 최신화

백업이 과거 시점이면 alembic 버전도 과거다. 봇은 기동 시 자동으로 `upgrade head`를 돌리므로
그냥 실행해도 되고, 먼저 확인하고 싶으면 수동으로:

```bat
.venv\Scripts\python.exe -m alembic upgrade head
```

## 5. 검증 후 기동

```bat
.venv\Scripts\python.exe -m pytest -q
run.bat
:: 0단계에서 끈 것을 되돌린다 — 예약 작업이 SCV 브리지도 다시 띄운다.
schtasks /change /tn BBS_Bots_Watch /enable
```

기동 로그(`logs\bot.log`)에서 다음 3줄을 확인한다.

- `alembic upgrade completed`
- `logged in: BBS#...`
- `command sync: [...]`

그리고 `!hp`(텔레그램)로 레지스트리의 루프가 전부 다시 도는지 본다.

---

## 잃는 것

백업 시점 이후의 **구독 변경·알림 dedup 기록·사용 통계**가 사라진다. 실질 영향:

| 데이터 | 복구 후 증상 |
|---|---|
| `notification_state` | 이미 보낸 알림을 **다시 보낼 수 있음** (dedup 키 유실). 백업이 오래됐다면 기동 직후 중복 DM 주의 |
| 구독자 테이블 | 백업 이후 가입/해지가 되돌아감 |
| `loop_health` | 통계만 리셋. 동작 무관 |
| `ban_strikes` / `temp_bans` | 리셋. 남용자 사다리가 초기화됨 |

중복 DM이 걱정되면 복구 직후 `notification_state`에 오늘 날짜 키를 미리 채워 넣는 것보다,
**루프가 처음 도는 시간대를 피해 기동**하는 편이 간단하다.

## 백업이 만들어지는 시점

자동 백업: `wal_checkpoint_loop`가 하루 한 번 `data/backups/bbs-YYYYMMDD.db`(SQLite online backup, 최근 7개 보관)를 만들고, 실패하면 텔레그램 1회(`DB backup`). 마이그레이션 같은 위험 작업 전에는 따로 수동으로 만든다.

수동 백업은 봇을 멈추고 복사한다(WAL 모드라 살아 있는 프로세스 옆에서 복사하면 `-wal`의 최신 커밋이 빠진다):

```bat
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'bot\.py|run\.bat' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"
copy data\bbs.db data\bbs.db.pre<작업명>-%DATE%.bak
```

파일명은 **반드시 `.bak`으로 끝나야** `dir data\*.bak`에 잡힌다.

상시 백업은 위 자동 일일 백업(`data/backups/`, 7일치)과 **USB 미러**(수동, 위처럼 봇을 멈춘 뒤 복사)이고 로컬 `.bak`은 마이그레이션·수동 DB 수정 직전에만 만드는
작업용이다. 작업이 끝나고 USB 복사가 한 번 지나가면 로컬 `.bak`은 지운다(2026-09-07 정책).
