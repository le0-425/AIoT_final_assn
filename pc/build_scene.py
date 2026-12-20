"""
build_scene.py  (PC)
--------------------
마인크래프트 안에 '손가락 타이머' 디지털 트윈 촬영 장면을 자동으로 짓는다.

  - 플레이어가 바라보는 방향 앞쪽에 나무 바닥 + 흰색(석영) 벽
  - 벽 앞 가운데: 타이머 블록 기둥 자리 (최대 10칸, 바닥에 금 블록 표시)
  - 왼쪽: 주방 (조리대, 화로, 작업대, 가마솥)
  - 오른쪽: 침실 (침대 모양, 협탁)
  - 벽 위쪽 조명(발광석)
  - 기둥 좌표를 timer_pos.json 에 저장 → finger_timer_controller.py 가 이 자리에 기둥을 세움

사용법
  1) Spigot 서버 실행 + 마인크래프트 접속, 장면을 만들 평평한 곳에 서서 '벽을 세울 방향'을 바라본다
  2) py -3.12 build_scene.py           # 장면 생성
     py -3.12 build_scene.py --remove  # 장면 삭제(공기로 되돌림)
"""
import argparse
import json
import os

from mcpi.minecraft import Minecraft
from mcpi.connection import RequestError

# ---- 블록 ID (마인크래프트 레거시 ID, RaspberryJuice가 변환) ----
AIR, STONE, PLANKS, QUARTZ, GLOWSTONE = 0, 1, 5, 155, 89
FURNACE, CRAFTING, CAULDRON, BOOKSHELF = 61, 58, 118, 47
WOOL, GOLD = 35, 41
RED, WHITE, BROWN = 14, 0, 12

WIDTH = 6      # 가운데에서 좌우로 6칸 (총 13칸)
DEPTH = 8      # 플레이어 앞으로 8칸
HEIGHT = 12    # 벽 높이 (기둥 10칸 + 여유)

POS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "timer_pos.json")

mc = Minecraft.create()


def player_pos():
    try:
        return mc.player.getTilePos()
    except Exception:
        ids = [int(x) for x in mc.conn.sendReceive(b"world.getPlayerIds").split(b",") if x]
        if not ids:
            raise RequestError(b"no players online")
        return mc.entity.getTilePos(ids[0])


def facing():
    """플레이어가 바라보는 수평 방향 (forward 벡터, right 벡터)."""
    try:
        d = mc.player.getDirection()
        dx, dz = d.x, d.z
    except Exception:
        dx, dz = 0, 1            # 알 수 없으면 +Z 방향
    if abs(dx) >= abs(dz):
        f = (1 if dx > 0 else -1, 0)
    else:
        f = (0, 1 if dz > 0 else -1)
    r = (-f[1], f[0])            # 오른쪽 방향
    return f, r


def make_mapper(origin, f, r):
    def at(right, up, fwd):
        return (origin.x + r[0] * right + f[0] * fwd,
                origin.y + up,
                origin.z + r[1] * right + f[1] * fwd)
    return at


def box(at, r0, r1, u0, u1, f0, f1, block, data=0):
    a = at(r0, u0, f0)
    b = at(r1, u1, f1)
    mc.setBlocks(a[0], a[1], a[2], b[0], b[1], b[2], block, data)


def build(at):
    # 공간 비우기
    box(at, -WIDTH - 1, WIDTH + 1, 0, HEIGHT + 1, 1, DEPTH + 1, AIR)
    # 바닥, 벽
    box(at, -WIDTH, WIDTH, -1, -1, 0, DEPTH, PLANKS)
    box(at, -WIDTH, WIDTH, 0, HEIGHT, DEPTH, DEPTH, QUARTZ)
    # 조명
    for x in (-WIDTH + 1, -2, 2, WIDTH - 1):
        mc.setBlock(*at(x, HEIGHT, DEPTH - 1), GLOWSTONE)
    # 타이머 기둥 자리 표시 (바닥 금 블록)
    mc.setBlock(*at(0, -1, DEPTH - 1), GOLD)

    # 주방 (왼쪽)
    box(at, -WIDTH + 1, -3, 0, 0, DEPTH - 1, DEPTH - 1, STONE)      # 조리대
    mc.setBlock(*at(-WIDTH + 1, 1, DEPTH - 1), FURNACE)
    mc.setBlock(*at(-WIDTH + 2, 1, DEPTH - 1), CRAFTING)
    mc.setBlock(*at(-3, 0, DEPTH - 2), CAULDRON)

    # 침실 (오른쪽): 침대 모양(빨간 양털 2칸 + 흰 베개), 협탁
    mc.setBlock(*at(4, 0, DEPTH - 1), WOOL, WHITE)
    mc.setBlock(*at(4, 0, DEPTH - 2), WOOL, RED)
    mc.setBlock(*at(4, 0, DEPTH - 3), WOOL, RED)
    mc.setBlock(*at(5, 0, DEPTH - 1), BOOKSHELF)
    mc.setBlock(*at(3, 0, DEPTH - 1), WOOL, BROWN)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--remove", action="store_true", help="저장된 장면을 지움")
    args = ap.parse_args()

    if args.remove:
        if not os.path.exists(POS_FILE):
            raise SystemExit("timer_pos.json 이 없어 지울 장면 위치를 모릅니다.")
        s = json.load(open(POS_FILE, encoding="utf-8"))
        origin = type("P", (), s["origin"])
        at = make_mapper(origin, tuple(s["forward"]), tuple(s["right"]))
        box(at, -WIDTH - 1, WIDTH + 1, -1, HEIGHT + 1, 0, DEPTH + 1, AIR)
        os.remove(POS_FILE)
        mc.postToChat("[장면] 촬영 장면을 삭제했습니다.")
        return

    p = player_pos()
    f, r = facing()
    at = make_mapper(p, f, r)
    build(at)

    col = at(0, 0, DEPTH - 1)   # 기둥 바닥 칸 (금 블록 바로 위)
    json.dump({"x": col[0], "y": col[1], "z": col[2],
               "origin": {"x": p.x, "y": p.y, "z": p.z},
               "forward": list(f), "right": list(r)},
              open(POS_FILE, "w", encoding="utf-8"), indent=2)
    mc.postToChat("[장면] 손가락 타이머 촬영 장면 완성! 금 블록 위에 타이머 기둥이 생깁니다.")
    print(f"[OK] 장면 생성 완료. 기둥 위치 {col} → {POS_FILE}")


if __name__ == "__main__":
    main()
