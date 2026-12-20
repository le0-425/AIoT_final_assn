"""
finger_timer_controller.py  (PC)
--------------------------------
Section 5 실습 소스코드(감정 → 블록 배치)를 손가락 숫자 타이머용으로 바꾼 판단·제어 프로그램.

  인지   : Mobius finger 컨테이너 구독(sub_finger) → MQTT 알림으로 손가락 숫자 수신
  판단   : 최근 15초 동안 같은 숫자(1~10)가 80% 이상이면 타이머 확정
  실행   : Minecraft에 N분 타이머 시작(채팅 알림 + 블록 기둥, 1분마다 1개 제거)
  피드백 : 타이머 상태를 Mobius timer 컨테이너에 기록하고, 다음 판단에 참고
           (같은 숫자로 이미 동작 중이면 재시작 X, 다른 숫자면 교체)

실행 순서: Spigot 서버 실행 → Minecraft 접속 → python finger_timer_controller.py
필요 패키지: pip install requests paho-mqtt mcpi
"""

import json
import os
import threading
import time
from collections import deque
from datetime import datetime

import requests
import paho.mqtt.client as mqtt
from mcpi.minecraft import Minecraft
from mcpi.connection import RequestError

# ========= Mobius / MQTT 설정 (서버 값 반영) =========
MOBIUS_HOST = "192.168.35.75"   # 나의 IoT 서버 주소 (리소스브라우저 주소)
HTTP_PORT   = 7579
CSE_BASE    = "Mobius"
CSE_ID      = "Mobius2"
MQTT_HOST   = "localhost"       # Mobius·MQTT 브로커가 이 노트북에 있으므로 localhost (브로커가 외부 IP 접속을 거부함)
MQTT_PORT   = 1883

AE_NAME     = "LSW_DEMO"     # 리소스브라우저의 AE 이름
AE_ID       = f"S{AE_NAME}"
CLIENT_ID   = "finger_timer"

CNT_NAME    = "finger"       # 손가락 숫자 컨테이너 (Raspberry Pi가 저장)
SUB_RN      = "sub_finger"
TIMER_CNT   = "timer"        # 타이머 상태 컨테이너 (이 프로그램이 저장)

# ========= 판단 조건 =========
WINDOW_SEC   = 5.0           # 최근 몇 초를 볼지
RATIO        = 0.8           # 같은 숫자 비율 기준
MIN_COVERAGE = 0.8           # 창(15초) 중 최소 이 비율만큼 데이터가 있어야 판단 (손 내린 직후 오판 방지)
JUDGE_PERIOD = 0.5           # 판단 주기(초)
MINUTE_SEC   = 60            # 테스트할 때 6 정도로 줄이면 1분이 6초로 빨라짐

# ========= 타이머 블록 표시 =========
DX, DY, DZ = 2, 0, 0         # 플레이어 기준 블록 기둥 위치 (기본: 오른쪽 2칸)
WOOL = 35                    # 양털 블록 ID
COLOR_OK, COLOR_WARN, COLOR_LAST = 5, 4, 14   # 연두, 노랑, 빨강
END_BLOCK = (152, 0)         # 종료 표시: 레드스톤 블록
# build_scene.py 로 만든 촬영 장면이 있으면 그 고정 좌표에 기둥을 세운다
POS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "timer_pos.json")


def column_base():
    """타이머 기둥 바닥 좌표: timer_pos.json 이 있으면 고정 위치, 없으면 플레이어 옆."""
    if os.path.exists(POS_FILE):
        with open(POS_FILE, encoding="utf-8") as fp:
            s = json.load(fp)
        return s["x"], s["y"], s["z"]
    p = _get_player_pos()
    return p.x + DX, p.y + DY, p.z + DZ

# ========= Minecraft 연결 =========
mc = Minecraft.create()      # 같은 PC면 기본값(localhost:4711)
mc_lock = threading.Lock()   # mcpi는 스레드 안전하지 않으므로 잠금 사용

HEADERS = {"Accept": "application/json", "X-M2M-Origin": AE_ID}
BASE_URL = f"http://{MOBIUS_HOST}:{HTTP_PORT}/{CSE_BASE}/{AE_NAME}"


# ------------------------------------------------------------------
# Minecraft 도우미 (Section 5 코드의 _get_player_pos 재사용)
# ------------------------------------------------------------------
def _get_player_pos():
    """플레이어 현재 좌표(기본 바인딩 → 없으면 첫 접속자)."""
    try:
        return mc.player.getTilePos()
    except Exception:
        pass
    ids_csv = mc.conn.sendReceive(b"world.getPlayerIds")
    ids = [int(x) for x in ids_csv.split(b",") if x]
    if not ids:
        raise RequestError(b"no players online")
    return mc.entity.getTilePos(ids[0])


def chat(msg):
    with mc_lock:
        try:
            mc.postToChat(msg)
        except Exception as e:
            print(f"[MC-ERROR] {e}")
    print(f"[CHAT] {msg}")


# ------------------------------------------------------------------
# Mobius 도우미
# ------------------------------------------------------------------
def ensure_container(name):
    """timer 컨테이너가 없으면 만든다(이미 있으면 409 → OK)."""
    h = dict(HEADERS, **{"X-M2M-RI": "ri-cnt", "Content-Type": "application/vnd.onem2m-res+json; ty=3"})
    r = requests.post(BASE_URL, headers=h, json={"m2m:cnt": {"rn": name, "mni": 100}}, timeout=5)
    print(f"[CNT] {name}: {'created' if r.status_code == 201 else 'exists' if r.status_code == 409 else r.status_code}")


def ensure_subscription():
    """finger 컨테이너에 구독 생성 (Section 5 코드와 동일 구조)."""
    url = f"{BASE_URL}/{CNT_NAME}"
    h = dict(HEADERS, **{"X-M2M-RI": "ri-sub", "Content-Type": "application/vnd.onem2m-res+json; ty=23"})
    payload = {"m2m:sub": {
        "rn": SUB_RN,
        "enc": {"net": [3]},
        "nu": [f"mqtt://{MQTT_HOST}/{AE_ID}?ct=json"],
        "exc": 0,
    }}
    # 예전에 다른 주소(nu)로 만든 구독이 남아 있으면 알림이 안 오므로, 지우고 새로 만든다
    requests.delete(f"{url}/{SUB_RN}", headers=dict(HEADERS, **{"X-M2M-RI": "ri-sub-del"}), timeout=5)
    res = requests.post(url, headers=h, json=payload, timeout=5)
    if res.status_code == 201:
        print("[SUB] created")
    elif res.status_code == 409:
        print("[SUB] already exists → OK")
    else:
        print(f"[SUB-ERROR] {res.status_code} {res.text}")


def write_timer_state(state):
    """피드백: 타이머 상태를 timer 컨테이너에 CIN으로 기록."""
    h = dict(HEADERS, **{"X-M2M-RI": "ri-timer", "Content-Type": "application/vnd.onem2m-res+json; ty=4"})
    try:
        requests.post(f"{BASE_URL}/{TIMER_CNT}", headers=h,
                      json={"m2m:cin": {"con": json.dumps(state, ensure_ascii=False)}}, timeout=3)
    except Exception as e:
        print(f"[TIMER-STATE-ERROR] {e}")


def read_timer_state():
    """피드백: timer 컨테이너의 최신 상태(la)를 읽는다. 실패하면 None."""
    h = dict(HEADERS, **{"X-M2M-RI": "ri-timer-la"})
    try:
        r = requests.get(f"{BASE_URL}/{TIMER_CNT}/la", headers=h, timeout=2)
        if r.status_code == 200:
            return json.loads(r.json()["m2m:cin"]["con"])
    except Exception:
        pass
    return None


# ------------------------------------------------------------------
# 실행: Minecraft 타이머
# ------------------------------------------------------------------
class MinecraftTimer:
    def __init__(self):
        self.thread = None
        self.stop_evt = threading.Event()
        self.minutes = 0
        self.blocks = []          # 쌓은 블록 좌표 (아래 → 위)
        self.state = {"state": "idle", "minutes": 0}

    def running(self):
        return self.thread is not None and self.thread.is_alive()

    def start(self, minutes):
        replaced = self.running()
        if replaced:
            self.cancel(reason="replaced")
        self.minutes = minutes
        self.stop_evt = threading.Event()
        self.thread = threading.Thread(target=self._run, args=(minutes, replaced), daemon=True)
        self.thread.start()

    def cancel(self, reason="cancelled"):
        if self.running():
            self.stop_evt.set()
            self.thread.join(timeout=3)
        self._clear_blocks()
        self._set_state(reason, self.minutes)

    # --- 내부 ---
    def _set_state(self, state, minutes, remaining=None):
        self.state = {"state": state, "minutes": minutes, "remaining": remaining,
                      "time": datetime.now().isoformat(timespec="seconds")}
        write_timer_state(self.state)

    def _color(self, remaining):
        return COLOR_LAST if remaining <= 1 else COLOR_WARN if remaining <= 3 else COLOR_OK

    def _build_column(self, n):
        x, y, z = column_base()
        with mc_lock:
            for i in range(n):
                mc.setBlock(x, y + i, z, WOOL, self._color(n))
        self.blocks = [(x, y + i, z) for i in range(n)]

    def _recolor(self, remaining):
        with mc_lock:
            for (x, y, z) in self.blocks:
                mc.setBlock(x, y, z, WOOL, self._color(remaining))

    def _remove_top(self):
        if self.blocks:
            x, y, z = self.blocks.pop()
            with mc_lock:
                mc.setBlock(x, y, z, 0)

    def _clear_blocks(self):
        with mc_lock:
            for (x, y, z) in self.blocks:
                try:
                    mc.setBlock(x, y, z, 0)
                except Exception:
                    pass
        self.blocks = []

    def _run(self, minutes, replaced):
        try:
            self._build_column(minutes)
        except Exception as e:
            print(f"[MC-ERROR] 블록 기둥 생성 실패: {e}")
        chat(f"[타이머] {'새 타이머로 교체 → ' if replaced else ''}{minutes}분 타이머 시작!")
        self._set_state("running", minutes, minutes)

        for remaining in range(minutes - 1, -1, -1):
            if self.stop_evt.wait(MINUTE_SEC):        # 1분 대기 (취소되면 즉시 종료)
                return
            self._remove_top()
            if remaining > 0:
                self._recolor(remaining)
                chat(f"[타이머] 남은 시간 {remaining}분")
                self._set_state("running", minutes, remaining)

        # 종료: 기둥 자리에 레드스톤 블록을 5초간 표시
        end_pos = None
        try:
            end_pos = column_base()
            with mc_lock:
                mc.setBlock(*end_pos, *END_BLOCK)
        except Exception:
            pass
        chat(f"[타이머] {minutes}분 타이머 종료!")
        self._set_state("done", minutes, 0)
        if end_pos is not None:
            if self.stop_evt.wait(5):      # 그 사이 새 타이머가 시작되면 지우지 않음
                return
            with mc_lock:
                try:
                    mc.setBlock(*end_pos, 0)
                except Exception:
                    pass


timer = MinecraftTimer()


# ------------------------------------------------------------------
# 판단: 최근 15초 중 같은 숫자 80% 이상
# ------------------------------------------------------------------
samples = deque()            # (수신 시각, 숫자)
samples_lock = threading.Lock()
armed = {"value": None}      # 같은 숫자로 연속 재확정되는 것 방지


def parse_value(con):
    """con 값에서 손가락 숫자를 꺼낸다. "7", 7, {"v":7}, {"count":7} 모두 허용."""
    if isinstance(con, (int, float)):
        return int(con)
    s = str(con).strip()
    try:
        obj = json.loads(s)
        if isinstance(obj, dict):
            for k in ("v", "value", "count", "finger"):
                if k in obj:
                    return int(float(obj[k]))
        return int(float(obj))
    except Exception:
        return int(float(s))


def judge(now=None):
    """현재 창으로 타이머 확정 여부를 판단. 확정되면 분(1~10), 아니면 None."""
    now = now or time.time()
    with samples_lock:
        while samples and now - samples[0][0] > WINDOW_SEC:
            samples.popleft()
        data = list(samples)
    if not data:
        return None
    if now - data[0][0] < WINDOW_SEC * MIN_COVERAGE:      # 아직 15초치 데이터가 안 쌓임
        return None
    values = [v for _, v in data]
    best = max(set(values), key=values.count)
    ratio = values.count(best) / len(values)
    if 1 <= best <= 10 and ratio >= RATIO:
        return best
    return None


def on_new_value(v, now=None):
    now = now or time.time()
    with samples_lock:
        samples.append((now, v))
    # 손을 내리면(0) 같은 숫자도 다시 확정 가능 상태로 (다른 숫자는 언제든 확정 가능)
    if v == 0:
        armed["value"] = None


def decide_and_act(minutes):
    """피드백을 참고해 실행 여부 결정."""
    state = read_timer_state() or timer.state
    if armed["value"] == minutes:
        return  # 같은 손동작을 계속 유지 중 → 재확정하지 않음
    if timer.running() and state.get("state") == "running" and state.get("minutes") == minutes:
        print(f"[JUDGE] {minutes}분 타이머가 이미 동작 중 → 유지")
    else:
        print(f"[JUDGE] {minutes} 확정 → 타이머 {'교체' if timer.running() else '시작'}")
        timer.start(minutes)
    armed["value"] = minutes
    with samples_lock:
        samples.clear()      # 다음 판단은 새 15초로


def judge_loop():
    while True:
        m = judge()
        if m is not None:
            decide_and_act(m)
        time.sleep(JUDGE_PERIOD)


# ========= MQTT 콜백 =========
DEBUG_MQTT = True             # 알림이 안 올 때 원인 확인용 (정상 동작하면 False)


def on_message(client, userdata, msg):
    raw = msg.payload.decode(errors="replace")
    if DEBUG_MQTT:
        print(f"[MQTT-RAW] {msg.topic} {raw[:300]}")
    try:
        payload = json.loads(raw)
        sgn = payload.get("pc", payload).get("m2m:sgn", payload.get("m2m:sgn"))
        if sgn.get("vrq"):          # 구독 생성 확인 메시지 → 무시
            return
        cin = sgn["nev"]["rep"]["m2m:cin"]
        v = parse_value(cin["con"])
        if 0 <= v <= 10:
            on_new_value(v)
            print(f"[NOTI] finger = {v}")
    except Exception as e:
        if DEBUG_MQTT:
            print(f"[NOTI-PARSE-ERROR] {e}")


# ========= 실행 =========
if __name__ == "__main__":
    ensure_container(TIMER_CNT)
    ensure_subscription()
    chat("[타이머] 손가락 숫자 타이머 준비 완료 (1~10을 5초 동안 보여주세요)")

    threading.Thread(target=judge_loop, daemon=True).start()

    try:   # paho-mqtt 2.x
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION1, client_id=CLIENT_ID, clean_session=True)
    except AttributeError:  # paho-mqtt 1.x
        client = mqtt.Client(client_id=CLIENT_ID, clean_session=True)
    client.on_message = on_message
    client.connect(MQTT_HOST, MQTT_PORT, 60)
    # CSE_ID가 서버와 달라도 받을 수 있도록 와일드카드(+)로 구독
    topic = f"/oneM2M/req/+/{AE_ID}/#"
    client.subscribe(topic, qos=0)
    print(f"[MQTT] Subscribed : {topic}")
    client.loop_forever()
