#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
网页聊天室：公开+私密密码房间 + 记住我登录
超级管理员：zs 密码：237654qzz
"""

import asyncio
import json
import os
import socket
import threading
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse

import websockets

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
USERS_FILE = os.path.join(BASE_DIR, "users.json")
HTML_FILE = os.path.join(BASE_DIR, "index.html")

HTTP_PORT = 8000
WS_PORT = 8001

SUPER_ADMIN_NAME = "zs"
SUPER_ADMIN_PWD = "237654qzz"

users = {}
# 房间结构更新
# room_name: {
#   "users": {username:ws},
#   "admins": set(),
#   "is_private": bool,
#   "room_pwd": str  # 私密房间密码，公开房间为空字符串
# }
rooms = {}
taken = set()
banned = {}


def is_super_admin(username):
    return username == SUPER_ADMIN_NAME


def load_users():
    global users
    if os.path.exists(USERS_FILE):
        try:
            with open(USERS_FILE, "r", encoding="utf-8") as f:
                users = json.load(f)
        except Exception:
            users = {}


def save_users():
    try:
        with open(USERS_FILE, "w", encoding="utf-8") as f:
            json.dump(users, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


async def ws_send(ws, obj):
    try:
        await ws.send(json.dumps(obj, ensure_ascii=False))
    except Exception:
        pass


def online_list(room_name):
    if room_name not in rooms:
        return []
    res = []
    for u in rooms[room_name]["users"]:
        if is_super_admin(u):
            role = "super"
        elif u in rooms[room_name]["admins"]:
            role = "admin"
        else:
            role = "normal"
        res.append({"name": u, "role": role})
    return res


async def room_notice(room_name, text):
    if room_name not in rooms:
        return
    payload = {"type": "sys", "text": text, "online": online_list(room_name)}
    for ws in list(rooms[room_name]["users"].values()):
        await ws_send(ws, payload)


async def broadcast_rooms():
    # 只推送【公开房间】给大厅，私密房间不对外广播
    public_rooms = [r for r in rooms.keys() if not rooms[r]["is_private"]]
    data = {"type": "rooms", "rooms": sorted(public_rooms)}
    for room in list(rooms.values()):
        for ws in list(room["users"].values()):
            await ws_send(ws, data)


def leave_room_sync(username, room_name, ws):
    if room_name in rooms and rooms[room_name]["users"].get(username) is ws:
        del rooms[room_name]["users"][username]
        rooms[room_name]["admins"].discard(username)
        if not rooms[room_name]["users"]:
            del rooms[room_name]
        return True
    return False


class Session:
    def __init__(self, ws):
        self.ws = ws
        self.user = None
        self.room = None


async def handler(websocket, path=None):
    sess = Session(websocket)
    try:
        async for raw in websocket:
            try:
                data = json.loads(raw)
            except Exception:
                continue
            await dispatch(sess, data.get("action"), data)
    except Exception:
        pass
    finally:
        banned.pop(websocket, None)
        if sess.user:
            if sess.room:
                if leave_room_sync(sess.user, sess.room, websocket):
                    await room_notice(sess.room, "%s 离开了房间" % sess.user)
                sess.room = None
            taken.discard(sess.user)
            await broadcast_rooms()


async def dispatch(sess, action, data):
    ws = sess.ws

    if action == "register":
        un = (data.get("user") or "").strip()
        pwd = (data.get("pwd") or "").strip()
        if not un or not pwd:
            return await ws_send(ws, {"type": "auth", "ok": False, "msg": "用户名和密码都不能为空"})
        if len(un) > 16:
            return await ws_send(ws, {"type": "auth", "ok": False, "msg": "用户名最多 16 个字"})
        if un == SUPER_ADMIN_NAME:
            return await ws_send(ws, {"type": "auth", "ok": False, "msg": "该账号是超级管理员，不能注册"})
        if un in users:
            return await ws_send(ws, {"type": "auth", "ok": False, "msg": "该用户名已被注册"})
        users[un] = pwd
        save_users()
        return await ws_send(ws, {"type": "auth", "ok": True, "mode": "register", "msg": "注册成功，请登录"})

    if action == "login":
        un = (data.get("user") or "").strip()
        pwd = (data.get("pwd") or "").strip()

        if un == SUPER_ADMIN_NAME:
            if pwd == SUPER_ADMIN_PWD:
                if un in taken:
                    return await ws_send(ws, {"type": "auth", "ok": False, "msg": "该账号已在别处登录"})
                taken.add(un)
                sess.user = un
                public_rooms = [r for r in rooms.keys() if not rooms[r]["is_private"]]
                return await ws_send(ws, {"type": "auth", "ok": True, "mode": "login", "user": un,
                                          "msg": "超级管理员登录成功", "rooms": sorted(public_rooms)})
            else:
                return await ws_send(ws, {"type": "auth", "ok": False, "msg": "超级管理员密码错误"})

        if un not in users:
            return await ws_send(ws, {"type": "auth", "ok": False, "msg": "用户不存在，请先注册"})
        if users[un] != pwd:
            return await ws_send(ws, {"type": "auth", "ok": False, "msg": "密码错误"})
        if un in taken:
            return await ws_send(ws, {"type": "auth", "ok": False, "msg": "该账号已在别处登录"})
        taken.add(un)
        sess.user = un
        public_rooms = [r for r in rooms.keys() if not rooms[r]["is_private"]]
        return await ws_send(ws, {"type": "auth", "ok": True, "mode": "login", "user": un,
                                  "msg": "登录成功", "rooms": sorted(public_rooms)})

    if not sess.user:
        return await ws_send(ws, {"type": "err", "msg": "请先登录"})

    if action == "rooms":
        public_rooms = [r for r in rooms.keys() if not rooms[r]["is_private"]]
        return await ws_send(ws, {"type": "rooms", "rooms": sorted(public_rooms)})

    # 创建房间：支持公开/私密、设置房间密码
    if action == "create_room":
        room = (data.get("room") or "").strip()
        is_private = bool(data.get("is_private", False))
        room_pwd = data.get("room_pwd", "").strip()

        if not room:
            return await ws_send(ws, {"type": "room", "ok": False, "msg": "房间名不能为空"})
        if len(room) > 20:
            return await ws_send(ws, {"type": "room", "ok": False, "msg": "房间名最多 20 个字"})
        if room in rooms:
            return await ws_send(ws, {"type": "room", "ok": False, "msg": "房间已存在，换个名字"})
        # 私密房间必须填写密码
        if is_private and len(room_pwd) == 0:
            return await ws_send(ws, {"type": "room", "ok": False, "msg": "私密房间必须设置房间密码"})

        rooms[room] = {
            "users": {},
            "admins": set(),
            "is_private": is_private,
            "room_pwd": room_pwd
        }
        rooms[room]["admins"].add(sess.user)
        rooms[room]["users"][sess.user] = ws
        sess.room = room
        await ws_send(ws, {"type": "room", "ok": True, "room": room, "msg": "创建成功，你是管理员"})
        await room_notice(room, "%s 创建并进入房间" % sess.user)
        await broadcast_rooms()
        return

    # 加入房间：私密房间校验密码
    if action == "join_room":
        room = (data.get("room") or "").strip()
        input_pwd = data.get("room_pwd", "").strip()

        if room not in rooms:
            return await ws_send(ws, {"type": "room", "ok": False, "msg": "房间不存在"})
        if room in banned.get(ws, ()):
            return await ws_send(ws, {"type": "room", "ok": False, "msg": "你已被移出该房间，无法再次加入"})
        if sess.room == room:
            return await ws_send(ws, {"type": "room", "ok": True, "room": room, "msg": "已经在房间内"})

        # 私密房间密码校验；超级管理员免密码直接进入任意私密房间
        r_info = rooms[room]
        if r_info["is_private"] and not is_super_admin(sess.user):
            if input_pwd != r_info["room_pwd"]:
                return await ws_send(ws, {"type": "room", "ok": False, "msg": "私密房间密码错误，无法进入"})

        if sess.room:
            old = sess.room
            if leave_room_sync(sess.user, old, ws):
                await room_notice(old, "%s 离开了房间" % sess.user)

        rooms[room]["users"][sess.user] = ws
        sess.room = room
        await ws_send(ws, {"type": "room", "ok": True, "room": room, "msg": "加入成功"})
        await room_notice(room, "%s 进入房间" % sess.user)
        return

    if action == "leave_room":
        if sess.room:
            old = sess.room
            sess.room = None
            if leave_room_sync(sess.user, old, ws):
                await room_notice(old, "%s 离开了房间" % sess.user)
            await ws_send(ws, {"type": "left"})
            await broadcast_rooms()
        return

    if action == "send":
        room = sess.room
        text = (data.get("text") or "").strip()
        if not room or room not in rooms:
            return await ws_send(ws, {"type": "err", "msg": "你还没有进入房间"})
        if not text:
            return
        me = sess.user
        can_manage = is_super_admin(me) or (me in rooms[room]["admins"])
        low = text.lower()

        if low.startswith("kick "):
            if not can_manage:
                return await ws_send(ws, {"type": "err", "msg": "没有权限执行此操作"})
            target = text[5:].strip()
            if is_super_admin(target):
                return await ws_send(ws, {"type": "err", "msg": "不允许对超级管理员执行踢出操作"})
            if target not in rooms[room]["users"]:
                return await ws_send(ws, {"type": "err", "msg": "该用户不在房间里"})
            if target == me:
                return await ws_send(ws, {"type": "err", "msg": "不能踢自己"})
            t_ws = rooms[room]["users"][target]
            leave_room_sync(target, room, t_ws)
            banned.setdefault(t_ws, set()).add(room)
            await ws_send(t_ws, {"type": "kicked", "msg": "你被 %s 踢出房间" % me})
            public_rooms = [r for r in rooms.keys() if not rooms[r]["is_private"]]
            await ws_send(t_ws, {"type": "rooms", "rooms": sorted(public_rooms)})
            await room_notice(room, "%s 被 %s 踢出房间" % (target, me))
            await broadcast_rooms()
            return

        if low.startswith("giveadmin "):
            if not can_manage:
                return await ws_send(ws, {"type": "err", "msg": "没有权限执行此操作"})
            target = text[10:].strip()
            if is_super_admin(target):
                return await ws_send(ws, {"type": "err", "msg": "不能修改超级管理员权限"})
            if target not in rooms[room]["users"]:
                return await ws_send(ws, {"type": "err", "msg": "该用户不在房间里"})
            rooms[room]["admins"].add(target)
            await room_notice(room, "%s 获得管理员权限" % target)
            return

        if low.startswith("removeadmin "):
            if not can_manage:
                return await ws_send(ws, {"type": "err", "msg": "没有权限执行此操作"})
            target = text[12:].strip()
            if is_super_admin(target):
                return await ws_send(ws, {"type": "err", "msg": "不能修改超级管理员权限"})
            if target not in rooms[room]["admins"]:
                return await ws_send(ws, {"type": "err", "msg": "该用户不是管理员"})
            if not is_super_admin(me) and target == me:
                return await ws_send(ws, {"type": "err", "msg": "不能撤销自己的权限"})
            rooms[room]["admins"].discard(target)
            await room_notice(room, "%s 的管理员权限被撤销" % target)
            return

        if text.startswith("@"):
            parts = text[1:].split(" ", 1)
            if len(parts) < 2 or not parts[1].strip():
                return await ws_send(ws, {"type": "err", "msg": "格式：@昵称 消息内容"})
            target, content = parts[0].strip(), parts[1].strip()
            if target not in rooms[room]["users"]:
                return await ws_send(ws, {"type": "err", "msg": "该用户不在线"})
            packet = {"type": "private", "from": me, "to": target, "text": content}
            await ws_send(rooms[room]["users"][target], packet)
            if target != me:
                await ws_send(ws, packet)
            return

        packet = {"type": "chat", "from": me, "text": text}
        for ws_one in list(rooms[room]["users"].values()):
            await ws_send(ws_one, packet)
        return

    await ws_send(ws, {"type": "err", "msg": "未知操作：%s"})


class PageHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def do_GET(self):
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            try:
                with open(HTML_FILE, "rb") as f:
                    body = f.read()
            except Exception:
                body = "找不到 index.html，请把它和 chat_server.py 放在同一目录".encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                self.wfile.write(body)
            except Exception:
                pass
            return
        # ==========新增这一段，支持room.html==========
        if path == "/room.html":
            ROOM_HTML_FILE = os.path.join(BASE_DIR, "room.html")
            try:
                with open(ROOM_HTML_FILE, "rb") as f:
                    body = f.read()
            except Exception:
                body = "找不到 room.html，请把它和 chat_server.py 放在同一目录".encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                self.wfile.write(body)
            except Exception:
                pass
            return
        # ==========================================
        if path == "/favicon.ico":
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()


class PageServer(ThreadingHTTPServer):
    daemon_threads = True


def start_http():
    srv = PageServer(("0.0.0.0", HTTP_PORT), PageHandler)
    srv.serve_forever()


def local_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


async def main():
    load_users()
    threading.Thread(target=start_http, daemon=True).start()
    async with websockets.serve(handler, "0.0.0.0", WS_PORT, max_size=2 ** 20):
        print("=" * 60)
        print("  网页聊天室｜公开+私密密码房间｜记住我登录")
        print("  本机访问：  http://127.0.0.1:%d" % HTTP_PORT)
        print("  局域网访问：http://%s:%d" % (local_ip(), HTTP_PORT))
        print("  WebSocket端口：%d" % WS_PORT)
        print("  按 Ctrl+C 停止服务")
        print("=" * 60)
        await asyncio.Future()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n服务已停止")
