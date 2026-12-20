# 손가락 숫자 인식 기반 Minecraft 타이머 — 코드 구조와 동작 흐름

웹캠으로 펼친 손가락 개수(0~10)를 인식하고, 같은 숫자를 일정 시간 유지하면 Minecraft 안에 **N분 타이머**(블록 기둥 + 채팅 알림)를 띄우는 IoT 디지털 트윈 프로젝트입니다.
oneM2M 플랫폼 **Mobius**를 가운데 두고, Raspberry Pi(인지)와 PC(판단·실행)가 데이터를 주고받습니다.

---

## 1. 폴더 구조

```
finger_timer_project/
├── raspberrypi/
│   └── finger_recognition.py      웹캠 → 손가락 수 인식 → TAS(Thyme) 또는 Mobius로 전송
└── pc/
    ├── finger_timer_controller.py Mobius 구독 → 판단 → Minecraft 타이머 실행 + 상태 피드백
    ├── simulate_finger.py         웹캠 없이 Mobius에 숫자를 직접 넣는 테스트 도구
    ├── build_scene.py             촬영용 Minecraft 장면 생성/삭제, 기둥 좌표 저장
    └── timer_pos.json             build_scene.py가 만든 타이머 기둥 좌표 (controller가 읽음)
```

---

## 2. 전체 데이터 흐름

```
[웹캠]
   │ 영상 프레임
   ▼
finger_recognition.py (Raspberry Pi)
   │ 0.5초마다 손가락 수 "0"~"10"
   │   mqtt   : 로컬 브로커 /thyme/finger 토픽 → Thyme → Mobius
   │   socket : TCP 3105 → Thyme → Mobius
   │   http   : Mobius에 직접 CIN 생성
   ▼
Mobius  /{AE}/finger  컨테이너         ◀── simulate_finger.py (테스트용, HTTP로 직접 저장)
   │ sub_finger 구독 → MQTT 알림 (/oneM2M/req/+/S{AE}/#)
   ▼
finger_timer_controller.py (PC)
   │ ① 수신값을 시간창에 쌓음 → ② 판단 → ③ 타이머 실행
   │                                         │
   │       ┌─────────── 상태 기록/조회 ───────┤
   │       ▼                                 ▼
   │  Mobius /{AE}/timer 컨테이너     Minecraft (RaspberryJuice, mcpi)
   │  (피드백: 다음 판단에 참고)       채팅 알림 + 양털 블록 기둥
   │                                         ▲
   └──── timer_pos.json (기둥 좌표) ◀── build_scene.py
```

인지(Pi) → 저장(Mobius) → 판단·실행(PC) → 피드백(Mobius timer) 순서로 루프가 돕니다.

---

## 3. 파일별 상세

### 3.1 `raspberrypi/finger_recognition.py` — 인지·전송

**역할**: 웹캠 영상에서 양손의 손가락 수를 세어 주기적으로 보냅니다. 판단(유지 시간 체크)은 하지 않고 인식과 전송만 합니다.

| 구성 요소 | 설명 |
|---|---|
| 설정 상수 | `SEND_INTERVAL=0.5`(전송 주기), `SMOOTH_FRAMES=5`(평활화 프레임 수), `TAS_MODE`, TAS/Mobius 접속 정보 |
| `count_fingers(lm)` | 한 손의 랜드마크 21개로 펼친 손가락 수(0~5)를 셉니다. y좌표 대신 **거리 비교**를 써서 손이 기울어져도 동작합니다. <br>· 엄지: `dist(4, 9) > dist(2, 9) × 1.15` <br>· 나머지 네 손가락: `dist(손끝, 손목) > dist(PIP, 손목) × 1.1` |
| `HandDetector` | MediaPipe 버전에 맞춰 백엔드를 고릅니다. <br>· `mp.solutions.hands`가 있으면 legacy API <br>· 없으면(0.10.3x 이후) Tasks API `HandLandmarker`를 쓰고, `hand_landmarker.task` 모델이 없으면 자동으로 내려받습니다. <br>`process()`는 손별 랜드마크 목록을, `draw_landmarks()`는 미리보기 화면에 점과 선을 그립니다. |
| `Sender` | 전송 방식별 클라이언트입니다. <br>· `mqtt`: 로컬 브로커의 `TAS_TOPIC`(`/thyme/finger`)으로 publish <br>· `socket`: `{"ctname":"finger","con":...}<EOF>` 형식으로 TCP 전송 (구버전 Thyme) <br>· `http`: Mobius `finger` 컨테이너에 `m2m:cin` POST |
| `main()` | 메인 루프 (아래 참고) |

**메인 루프 동작**
1. `cv2.VideoCapture(camera, CAP_V4L2)`로 640×480 프레임을 읽고 좌우를 뒤집습니다(거울 모드).
2. 최대 두 손의 `count_fingers()` 결과를 더해 0~10을 구합니다.
3. 최근 5프레임의 **최빈값**을 써서 값이 흔들리지 않게 합니다.
4. 0.5초마다 `Sender.send(value)`로 보냅니다.
5. 미리보기 창에 숫자, 손 개수, FPS를 표시합니다. `q`를 누르면 종료합니다.

**실행 옵션**: `--camera N`, `--no-preview`(SSH 환경용), `--mode mqtt|socket|http|none`(`none`은 전송 없이 인식만 확인)

---

### 3.2 `pc/finger_timer_controller.py` — 판단·실행·피드백

**역할**: Mobius 알림으로 손가락 숫자를 받아, 일정 시간 같은 숫자가 유지되면 Minecraft에서 N분 타이머를 실행하고 그 상태를 Mobius에 기록합니다.

#### 설정
| 그룹 | 주요 상수 |
|---|---|
| Mobius/MQTT | `MOBIUS_HOST`, `HTTP_PORT`, `CSE_BASE`, `AE_NAME`(→ `AE_ID = "S"+AE_NAME`), `MQTT_HOST`, `CNT_NAME="finger"`, `SUB_RN="sub_finger"`, `TIMER_CNT="timer"` |
| 판단 조건 | `WINDOW_SEC`(판단 시간창), `RATIO=0.8`(같은 숫자 비율), `MIN_COVERAGE=0.8`(창 대비 최소 데이터 기간), `JUDGE_PERIOD=0.5`, `MINUTE_SEC=60`(테스트할 때 줄이면 빨라짐) |
| 블록 표시 | `DX,DY,DZ`(플레이어 기준 기둥 위치), 양털 색 `COLOR_OK(연두)/WARN(노랑)/LAST(빨강)`, 종료 블록 `END_BLOCK`(레드스톤 블록) |

> ⚠️ 주석에는 "15초"라고 적혀 있지만 현재 코드 값은 `WINDOW_SEC = 5.0`입니다. 실제 판단 시간창은 **5초**입니다.

#### 함수 묶음

**Minecraft 도우미**
- `_get_player_pos()`: 플레이어 좌표를 구합니다. 기본 바인딩이 실패하면 첫 번째 접속자 좌표를 씁니다.
- `column_base()`: 타이머 기둥의 바닥 좌표를 정합니다. `timer_pos.json`이 있으면 그 고정 좌표를, 없으면 플레이어 위치 + `(DX,DY,DZ)`를 씁니다.
- `chat(msg)`: Minecraft 채팅과 콘솔에 같이 출력합니다. mcpi는 스레드에 안전하지 않아서 모든 호출을 `mc_lock`으로 감쌉니다.

**Mobius 도우미**
- `ensure_container("timer")`: timer 컨테이너를 만듭니다. 201이면 생성, 409면 이미 있는 것이므로 그대로 진행합니다.
- `ensure_subscription()`: `finger` 아래의 `sub_finger` 구독을 **지운 뒤 다시 만듭니다**(예전 `nu` 주소가 남아 알림이 안 오는 문제 방지). 알림 주소는 `mqtt://{MQTT_HOST}/{AE_ID}?ct=json`입니다.
- `write_timer_state(state)` / `read_timer_state()`: timer 컨테이너에 상태 JSON을 CIN으로 쓰고, `la`(최신값)를 읽습니다.

#### `MinecraftTimer` 클래스 (실행)
타이머 하나를 별도 스레드에서 돌립니다.

| 메서드 | 동작 |
|---|---|
| `start(minutes)` | 실행 중인 타이머가 있으면 `cancel("replaced")`로 정리한 뒤 새 스레드로 `_run`을 시작합니다. |
| `cancel(reason)` | `stop_evt`를 세워 스레드를 멈추고, 블록을 지우고, 상태를 기록합니다. |
| `_run(minutes, replaced)` | ① 높이 N칸 양털 기둥 생성 → ② 채팅 "N분 타이머 시작" + 상태 `running` 기록 → ③ `MINUTE_SEC`마다 맨 위 블록을 하나씩 제거하고, 남은 시간에 따라 색을 바꾸고(3분 이하 노랑, 1분 이하 빨강), 채팅과 상태를 갱신 → ④ 끝나면 기둥 자리에 레드스톤 블록을 5초 동안 표시하고 상태를 `done`으로 기록 |

`stop_evt.wait(MINUTE_SEC)`로 기다리기 때문에, 중간에 취소되면 1분을 다 채우지 않고 바로 빠져나옵니다.

**기록되는 상태 예시** (timer 컨테이너 CIN)
```json
{"state": "running", "minutes": 5, "remaining": 3, "time": "2026-12-20T14:03:00"}
```
`state` 값은 `running`, `done`, `replaced`, `cancelled` 중 하나입니다.

#### 판단 로직
```
on_message (MQTT 스레드)
   └─ m2m:sgn 해석 → vrq(구독 확인)면 무시 → nev.rep.m2m:cin.con
      └─ parse_value(): "7", 7, {"v":7}, {"count":7} 등 여러 형식 허용
         └─ on_new_value(v): samples 덱에 (시각, 값) 추가, v==0이면 armed 해제

judge_loop (판단 스레드, 0.5초마다)
   └─ judge():
        · WINDOW_SEC보다 오래된 샘플 제거
        · 가장 오래된 샘플이 WINDOW_SEC×MIN_COVERAGE보다 최근이면 보류 (데이터 부족)
        · 최빈값이 1~10이고 비율 ≥ RATIO면 그 숫자를 확정
   └─ decide_and_act(minutes):
        · armed == minutes      → 같은 손동작을 계속 유지 중이므로 무시
        · 같은 분수로 이미 running → 유지 (재시작하지 않음)
        · 그 외                  → timer.start(minutes) (새로 시작 또는 교체)
        · armed = minutes, samples 비우기 (다음 판단은 새 시간창으로)
```

**피드백 규칙 정리**
- 같은 숫자를 계속 보여 줘도 타이머가 다시 시작되지 않습니다(`armed`).
- 다른 숫자를 보여 주면 언제든 타이머가 교체됩니다.
- 손을 내려 0이 들어오면 `armed`가 풀려서, 같은 숫자로 다시 시작할 수 있습니다.

#### 시작 순서 (`__main__`)
1. `ensure_container("timer")` → `ensure_subscription()`
2. Minecraft 채팅으로 준비 완료 알림
3. `judge_loop` 데몬 스레드 시작
4. paho-mqtt 클라이언트(1.x와 2.x 모두 지원)로 `/oneM2M/req/+/{AE_ID}/#`를 구독합니다. CSE ID가 달라도 받을 수 있도록 `+` 와일드카드를 씁니다. 이후 `loop_forever()`로 계속 대기합니다.

`DEBUG_MQTT = True`이면 MQTT로 들어온 원본 메시지와 파싱 오류를 출력합니다.

---

### 3.3 `pc/simulate_finger.py` — 테스트 입력기

**역할**: Raspberry Pi와 웹캠 없이 Mobius `finger` 컨테이너에 숫자를 직접 POST해서 controller를 시험합니다.

- 인자: `value`(보낼 숫자), `--sec`(보내는 시간, 기본 20초), `--interval`(간격, 기본 0.5초)
- `--sec` 동안 `--interval`마다 `{"m2m:cin":{"con":"<value>"}}`를 보내고 응답 코드를 출력합니다.

```bash
python simulate_finger.py 3            # 3을 20초 동안 전송 → 3분 타이머 시작
python simulate_finger.py 0 --sec 3    # 손 내림
python simulate_finger.py 5            # 5분 타이머로 교체
```

---

### 3.4 `pc/build_scene.py` — 촬영 장면 생성

**역할**: 플레이어가 서 있는 자리와 바라보는 방향을 기준으로 시연용 방(바닥, 벽, 주방, 침실, 조명)을 짓고, 타이머 기둥 좌표를 `timer_pos.json`에 저장합니다.

| 함수 | 설명 |
|---|---|
| `player_pos()` | 플레이어 타일 좌표를 구합니다. |
| `facing()` | 시선 방향을 동서남북 중 하나로 맞춰 `forward` 벡터를 정하고, `right = (-f.z, f.x)`를 구합니다. |
| `make_mapper(origin, f, r)` | `(right, up, fwd)` 상대 좌표를 월드 좌표로 바꾸는 함수 `at()`을 만듭니다. 방향에 상관없이 같은 배치를 쓸 수 있습니다. |
| `box(...)` | `at()` 기준 직육면체를 `mc.setBlocks`로 채웁니다. |
| `build(at)` | 공간을 비우고 → 나무 바닥(13×9) → 석영 벽(높이 12) → 발광석 조명 → 기둥 자리 금 블록 → 왼쪽 주방(조리대, 화로, 작업대, 가마솥) → 오른쪽 침실(양털 침대, 책장, 협탁) 순서로 짓습니다. |
| `main()` | 기본 실행: 장면을 짓고 `{x,y,z, origin, forward, right}`를 JSON으로 저장합니다. <br>`--remove`: JSON에 저장된 origin과 방향으로 같은 영역을 공기로 되돌리고 JSON을 지웁니다. |

### 3.5 `pc/timer_pos.json`
`build_scene.py`가 만들고 `finger_timer_controller.py`의 `column_base()`가 읽습니다.
- `x, y, z`: 기둥 바닥 칸 (금 블록 바로 위)
- `origin`, `forward`, `right`: 장면을 지울 때 쓰는 기준점과 방향

이 파일이 있으면 타이머 기둥이 항상 장면 안의 고정 위치에 세워집니다. 없으면 플레이어 옆에 세워집니다.

---

## 4. 실행 순서 요약

```bash
# PC 공통 준비
pip install requests paho-mqtt mcpi
# Spigot + RaspberryJuice 서버 실행 → Minecraft 접속

# (선택) 촬영 장면 만들기: 벽을 세울 방향을 바라본 채 실행
python pc/build_scene.py

# 판단·제어 실행
python pc/finger_timer_controller.py

# ── 웹캠 없이 시험할 때 ──
python pc/simulate_finger.py 3

# ── 실제 인식 (Raspberry Pi) ──
pip install opencv-python mediapipe paho-mqtt requests
node thyme.js                                   # Thyme에 finger 컨테이너와 /thyme/finger 토픽 연결
python3 raspberrypi/finger_recognition.py --camera <번호>
```

## 5. 환경 설정 체크리스트
- 세 스크립트의 `MOBIUS_HOST`, `AE_NAME`이 **같은 값인지** 확인하세요. 현재 `finger_timer_controller.py`는 `192.168.35.75 / LSW_DEMO`이고, `simulate_finger.py`와 `finger_recognition.py`는 `59.10.2.16 / AIDLab-Test`로 서로 다릅니다.
- `finger_recognition.py`의 `TAS_MODE`는 사용 중인 Thyme 버전에 맞춥니다(최신은 `mqtt`, 구버전은 `socket`).
- 빠르게 시험하려면 `MINUTE_SEC = 6` 정도로 줄였다가, 끝나면 60으로 되돌립니다.
- 엄지 인식이 불안정하면 `count_fingers()`의 `1.15` / `1.1` 배율을 조정합니다.
