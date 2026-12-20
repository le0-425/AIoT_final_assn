"""
simulate_finger.py  (PC, 웹캠 없이 테스트용)
-------------------------------------------
Raspberry Pi 대신 Mobius finger 컨테이너에 숫자를 0.5초마다 직접 저장한다.
finger_timer_controller.py 가 MQTT 알림을 받아 타이머를 실행하는지 확인할 때 사용.

    python simulate_finger.py 3          # 숫자 3을 20초 동안 전송 → 3분 타이머가 시작돼야 함
    python simulate_finger.py 5 --sec 30
    python simulate_finger.py 0 --sec 5  # 손 내림(0)
"""
import argparse
import time
import requests

MOBIUS_HOST = "59.10.2.16"
HTTP_PORT = 7579
CSE_BASE = "Mobius"
AE_NAME = "AIDLab-Test"
CNT_NAME = "finger"

ap = argparse.ArgumentParser()
ap.add_argument("value", type=int)
ap.add_argument("--sec", type=float, default=20)
ap.add_argument("--interval", type=float, default=0.5)
a = ap.parse_args()

url = f"http://{MOBIUS_HOST}:{HTTP_PORT}/{CSE_BASE}/{AE_NAME}/{CNT_NAME}"
headers = {"Accept": "application/json", "X-M2M-RI": "ri-sim", "X-M2M-Origin": "S" + AE_NAME,
           "Content-Type": "application/vnd.onem2m-res+json; ty=4"}
end = time.time() + a.sec
while time.time() < end:
    r = requests.post(url, headers=headers, json={"m2m:cin": {"con": str(a.value)}}, timeout=3)
    print(f"send {a.value} -> {r.status_code}")
    time.sleep(a.interval)
