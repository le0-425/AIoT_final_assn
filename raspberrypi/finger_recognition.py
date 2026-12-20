"""
finger_recognition.py  (Raspberry Pi 5)
---------------------------------------
facial_recognition.py 를 손가락 숫자 인식용으로 바꾼 코드.

웹캠 영상에서 MediaPipe Hands로 양손(최대 2개)의 랜드마크를 찾고,
펼친 손가락 개수를 합산(0~10)하여 약 0.5초마다 &Cube Thyme(TAS)으로 보낸다.
※ 15초 유지 판단은 PC의 판단·제어 프로그램이 담당한다(여기서는 인식·전송만).

실행 예)
    python3 finger_recognition.py                 # 미리보기 창 + MQTT(TAS) 전송
    python3 finger_recognition.py --no-preview    # 모니터 없이 실행(SSH)
    python3 finger_recognition.py --camera 1      # 웹캠 번호 지정 (v4l2-ctl --list-devices 로 확인)
    python3 finger_recognition.py --mode http     # Thyme 없이 Mobius에 직접 저장(테스트용)

필요 패키지:  pip install opencv-python mediapipe paho-mqtt requests
"""

import argparse
import json
import math
import socket
import time
from collections import deque

import cv2
import mediapipe as mp

# ===================== 설정 (내 환경에 맞게 수정) =====================
SEND_INTERVAL = 0.5          # 전송 주기(초)
SMOOTH_FRAMES = 5            # 최근 N프레임 최빈값으로 흔들림 완화

# ---- TAS 전송 방식 ----
# "mqtt"  : 최신 nCube-Thyme(thyme_tas.js가 로컬 MQTT 브로커 토픽을 구독하는 방식)
# "socket": 구버전 nCube-Thyme(TCP 3105 포트로 {"ctname","con"}<EOF> 전송하는 방식)
# "http"  : Thyme 없이 Mobius에 직접 CIN 생성 (동작 테스트용)
# ※ 실습에서 쓰던 facial_recognition.py의 전송 방식과 같은 것을 선택하세요.
TAS_MODE = "mqtt"

TAS_MQTT_HOST = "localhost"
TAS_MQTT_PORT = 1883
TAS_MQTT_USER = "keti_thyme"      # Thyme conf.js의 tas.connection 값과 동일하게
TAS_MQTT_PASS = "keti_thyme"
TAS_TOPIC = "/thyme/finger"       # thyme_tas.js의 getDataTopic.finger 와 동일하게

TAS_SOCKET_HOST = "127.0.0.1"
TAS_SOCKET_PORT = 3105

CNT_NAME = "finger"               # Mobius 컨테이너 이름

# http 모드에서만 사용
MOBIUS_HOST = "59.10.2.16"        # 나의 IoT 서버 주소
HTTP_PORT = 7579
CSE_BASE = "Mobius"
AE_NAME = "AIDLab-Test"           # 나의 AE 이름
# ====================================================================

TIP = [4, 8, 12, 16, 20]
PIP = [None, 6, 10, 14, 18]


def _dist(a, b):
    return math.hypot(a.x - b.x, a.y - b.y)


def count_fingers(lm):
    """한 손의 21개 랜드마크로 펼친 손가락 수(0~5)를 센다.
    손목(0)에서 손끝까지 거리가 손목~PIP 관절 거리보다 길면 '펴짐'으로 본다.
    (손이 기울어져도 동작하도록 y좌표 대신 거리 비교 사용)"""
    wrist = lm[0]
    n = 0
    # 엄지: 손끝(4)이 중지 MCP(9)에서 엄지 MCP(2)보다 충분히 멀면 펴짐
    if _dist(lm[4], lm[9]) > _dist(lm[2], lm[9]) * 1.15:
        n += 1
    # 나머지 네 손가락
    for tip, pip in zip(TIP[1:], PIP[1:]):
        if _dist(lm[tip], wrist) > _dist(lm[pip], wrist) * 1.1:
            n += 1
    return n


class HandDetector:
    """MediaPipe 버전에 따라 legacy(solutions) 또는 Tasks API를 사용."""

    def __init__(self, model_path="hand_landmarker.task"):
        self.mode = None
        if hasattr(mp, "solutions") and hasattr(mp.solutions, "hands"):
            self.hands = mp.solutions.hands.Hands(
                static_image_mode=False, max_num_hands=2, model_complexity=0,
                min_detection_confidence=0.6, min_tracking_confidence=0.5)
            self.draw = mp.solutions.drawing_utils
            self.conn = mp.solutions.hands.HAND_CONNECTIONS
            self.mode = "solutions"
        else:
            # 최신 mediapipe(0.10.3x~)는 solutions가 없어 Tasks API + 모델 파일 사용
            import os
            import urllib.request
            if not os.path.exists(model_path):
                url = ("https://storage.googleapis.com/mediapipe-models/hand_landmarker/"
                       "hand_landmarker/float16/latest/hand_landmarker.task")
                print(f"[INFO] 손 인식 모델 다운로드: {url}")
                urllib.request.urlretrieve(url, model_path)
            from mediapipe.tasks import python as mp_python
            from mediapipe.tasks.python import vision
            opts = vision.HandLandmarkerOptions(
                base_options=mp_python.BaseOptions(model_asset_path=model_path),
                running_mode=vision.RunningMode.VIDEO, num_hands=2,
                min_hand_detection_confidence=0.6, min_tracking_confidence=0.5)
            self.landmarker = vision.HandLandmarker.create_from_options(opts)
            self.mode = "tasks"
            self.t0 = time.time()

    def process(self, frame_bgr):
        """프레임에서 손 랜드마크 리스트(손마다 21개 점)를 반환."""
        rgb = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)
        if self.mode == "solutions":
            res = self.hands.process(rgb)
            if not res.multi_hand_landmarks:
                return [], None
            return [h.landmark for h in res.multi_hand_landmarks], res
        img = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
        res = self.landmarker.detect_for_video(img, int((time.time() - self.t0) * 1000))
        return list(res.hand_landmarks or []), res

    def draw_landmarks(self, frame, raw):
        if self.mode == "solutions" and raw is not None:
            for h in raw.multi_hand_landmarks:
                self.draw.draw_landmarks(frame, h, self.conn)
        elif self.mode == "tasks" and raw is not None:
            hgt, wid = frame.shape[:2]
            for hand in raw.hand_landmarks:
                for p in hand:
                    cv2.circle(frame, (int(p.x * wid), int(p.y * hgt)), 3, (0, 255, 0), -1)


# ------------------------- 전송부 -------------------------
class Sender:
    def __init__(self, mode):
        self.mode = mode
        if mode == "mqtt":
            import paho.mqtt.client as mqtt
            try:  # paho-mqtt 2.x
                self.cli = mqtt.Client(mqtt.CallbackAPIVersion.VERSION1, client_id="finger_tas")
            except AttributeError:  # paho-mqtt 1.x
                self.cli = mqtt.Client(client_id="finger_tas")
            if TAS_MQTT_USER:
                self.cli.username_pw_set(TAS_MQTT_USER, TAS_MQTT_PASS)
            self.cli.connect(TAS_MQTT_HOST, TAS_MQTT_PORT, 60)
            self.cli.loop_start()
        elif mode == "socket":
            self.sock = socket.create_connection((TAS_SOCKET_HOST, TAS_SOCKET_PORT), timeout=5)
            self._sock_send("hello")          # Thyme TAS 연결 확인 메시지
        elif mode == "http":
            import requests
            self.requests = requests
            self.url = f"http://{MOBIUS_HOST}:{HTTP_PORT}/{CSE_BASE}/{AE_NAME}/{CNT_NAME}"
            self.headers = {
                "Accept": "application/json",
                "X-M2M-RI": "ri-finger",
                "X-M2M-Origin": "S" + AE_NAME,
                "Content-Type": "application/vnd.onem2m-res+json; ty=4",
            }

    def _sock_send(self, con):
        msg = json.dumps({"ctname": CNT_NAME, "con": con}) + "<EOF>"
        self.sock.sendall(msg.encode())

    def send(self, value):
        con = str(value)
        try:
            if self.mode == "mqtt":
                self.cli.publish(TAS_TOPIC, con)
            elif self.mode == "socket":
                self._sock_send(con)
            elif self.mode == "http":
                self.requests.post(self.url, headers=self.headers,
                                   json={"m2m:cin": {"con": con}}, timeout=2)
        except Exception as e:
            print(f"[SEND-ERROR] {e}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--camera", type=int, default=0, help="웹캠 번호(/dev/videoN)")
    ap.add_argument("--no-preview", action="store_true", help="미리보기 창 끄기")
    ap.add_argument("--mode", choices=["mqtt", "socket", "http", "none"], default=TAS_MODE)
    args = ap.parse_args()

    cap = cv2.VideoCapture(args.camera, cv2.CAP_V4L2)
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
    if not cap.isOpened():
        raise SystemExit(f"웹캠 {args.camera}번을 열 수 없습니다. v4l2-ctl --list-devices 로 번호를 확인하세요.")

    detector = HandDetector()
    sender = Sender(args.mode) if args.mode != "none" else None
    print(f"[INFO] mediapipe={detector.mode}, send={args.mode}, topic/cnt={TAS_TOPIC}/{CNT_NAME}")

    recent = deque(maxlen=SMOOTH_FRAMES)
    last_send = 0.0
    fps_t, fps_n, fps = time.time(), 0, 0.0

    while True:
        ok, frame = cap.read()
        if not ok:
            print("[WARN] 프레임 읽기 실패"); time.sleep(0.1); continue
        frame = cv2.flip(frame, 1)                      # 거울 모드

        hands, raw = detector.process(frame)
        total = sum(count_fingers(h) for h in hands[:2])
        recent.append(total)
        value = max(set(recent), key=recent.count)      # 최근 N프레임 최빈값

        now = time.time()
        if now - last_send >= SEND_INTERVAL:
            if sender:
                sender.send(value)
            print(f"[SEND] finger={value} (hands={len(hands)})")
            last_send = now

        fps_n += 1
        if now - fps_t >= 1:
            fps, fps_t, fps_n = fps_n / (now - fps_t), now, 0

        if not args.no_preview:
            detector.draw_landmarks(frame, raw)
            cv2.putText(frame, f"Fingers: {value}", (10, 40), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (0, 255, 255), 3)
            cv2.putText(frame, f"hands {len(hands)}  {fps:.1f} fps", (10, 75),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 2)
            cv2.imshow("finger_recognition (q: quit)", frame)
            if cv2.waitKey(1) & 0xFF == ord("q"):
                break

    cap.release()
    cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
