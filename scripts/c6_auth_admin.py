"""Create a local C6 WebUI account without putting credentials on the command line."""
from __future__ import annotations

import getpass

from webui.services.auth_service import AuthService
from webui.services.paths import user_root


def main() -> int:
    username = input("C6 用户名（3–32 位）: ").strip()
    password = getpass.getpass("密码（10–128 位）: ")
    confirmation = getpass.getpass("再次输入密码: ")
    if password != confirmation:
        print("两次密码不一致；未创建账户。")
        return 2
    try:
        service = AuthService(user_root())
        user, token = service.register(username, password)
        service.logout(token)
    except (OSError, ValueError) as exc:
        print(f"账户创建失败：{exc}")
        return 1
    print(f"已创建本地账户：{user['username']}（id={user['id']}）。")
    print("请通过 C6 登录接口取得短期使用的 Bearer 会话；不要把密码或令牌写进脚本/日志。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
