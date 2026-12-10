"""可测性：用例声明它需要的测试能力（test_points[].needs），开测前和本次会话具备的能力比对，
缺能力的用例直接进「人工清单」，不再跑到一半才记 blocked。

能力从三处来：
  - 工具自带：改时间（qa_time）；USB / 无线 adb 连接时能杀进程重进（app_control）。同 WiFi 局域网直连没有 adb，默认杀不了进程。
    断网（qa_network）：只有 Android + USB 连接具备——关掉手机的 WiFi 和移动数据，桥走 USB 转发不受影响；无线 adb / 局域网直连一断网就失联，iOS 没有这个接口。
  - 项目声明：项目配置（profile）的 capabilities，写这个项目额外具备 / 不具备哪些能力、怎么用：
        "capabilities": {
          "iap": {"how": "GM [支付, FakePaySuccess]：不走商店直接走到账回调"},   # 对象 / 字符串 = 具备，how 给测试 AI 看
          "offline": {"how": "GM [网络, SetOffline] true / false"},
          "fresh_account": {"how": "GM [账号, ResetNewbie]，然后 app_control relaunch"},
          "kill_process": {"how": "桥命令 app.restart（局域网直连也能用）"},
          "build_variant": false                                               # false = 明确不具备
        }
  - 其余默认不具备（要人工）。
needs 的写法：能力名，可带参数说明，如 "build_variant:EndBoostMode=0"、"real_play:连败 3 局"；不在表里的名字一律当「只能人工」。
"""
import wireless as W

# 能力名 → 中文说法、默认是否具备、缺的时候怎么补（给项目程序看，docs/11 §9）
CAPS = {
    "time_travel": {"label": "改时间 / 跨天", "default": True, "fix": "工具自带 qa_time"},
    "kill_process": {"label": "杀进程重进 / 冷启动", "default": "adb", "fix": "用 USB / 无线 adb 连设备；或把桥包升到 1.11（桥自重启，局域网直连也能用）"},
    "offline": {"label": "断网 / 弱网", "default": "usb", "fix": "Android 用 USB 线连设备（工具自带 qa_network）；或加一个 GM 开关让网络层直接返回失败，在 capabilities.offline 声明"},
    "iap": {"label": "内购支付（沙盒）", "default": False, "fix": "加一个只在测试包生效的「假支付成功 / 失败」GM，在 capabilities.iap 声明"},
    "ads": {"label": "广告真实填充", "default": False, "fix": "加一个「假广告看完 / 没填充」GM，在 capabilities.ads 声明"},
    "fresh_account": {"label": "新号 / 重置新手引导", "default": False, "fix": "加一个清档并重置引导的 GM，在 capabilities.fresh_account 声明"},
    "build_variant": {"label": "需要另一种包（包内开关 / 资源不同）", "default": False, "fix": "把包内开关做成可被 GM 运行时覆盖，在 capabilities.build_variant 声明"},
    "real_play": {"label": "真实对局 / 人工时序", "default": False, "fix": "加一个直接造出对局结果（连胜 / 连败 / 指定步数）的 GM，在 capabilities.real_play 声明"},
    "long_wait": {"label": "长时间等待", "default": False, "fix": "能用改时间代替的改用 time_travel；否则人工"},
    "second_device": {"label": "第二台设备 / 第二个账号", "default": False, "fix": "人工"},
    "manual": {"label": "只能人工", "default": False, "fix": "人工"},
}


def cap_of(need):
    """needs 里的一项 → (能力名, 参数说明)。"""
    s = str(need or "").strip()
    name, _, arg = s.partition(":")
    return name.strip(), arg.strip()


CONNS = {"adb": "USB", "wadb": "无线 adb", "lan": "局域网直连", "ios": "iOS"}


def conn_of(serial, platform=None):
    """设备连接方式：adb（USB）/ wadb（无线 adb）/ lan（局域网直连桥，没有 adb）/ ios / None（还不知道用哪台设备）。"""
    if not serial:
        return None
    if platform == "ios":
        return "ios"
    if W.is_lan(serial):
        return "lan"
    return "wadb" if W.is_wireless(serial) else "adb"


def available(prof, conn=None, features=None):
    """这个项目在这种连接方式下具备的能力：{能力名: {ok, how}}。conn 不知道时按 adb 算（多数情况），拿到会话后再比一次。"""
    decl = (prof or {}).get("capabilities") if isinstance((prof or {}).get("capabilities"), dict) else {}
    out = {}
    for name, c in CAPS.items():
        d = c["default"]
        ok = (conn != "lan") if d == "adb" else (conn in (None, "adb")) if d == "usb" else bool(d)
        how = "工具自带" if ok else ""
        if d == "adb" and not ok and "app_restart" in (features or ()):
            ok, how = True, "桥自重启：app_control(op='reconnect', relaunch=true)"
        elif d == "adb" and not ok:
            how = "局域网直连没有 adb（桥包升到 1.11 后可以自重启）"
        if d == "usb":
            how = "工具自带：qa_network(op='offline') 断网、op='online' 恢复（关会话自动恢复）" if ok else \
                f"{CONNS.get(conn, conn)}断网后会和设备失联，改用 USB 线连 Android 设备"
        out[name] = {"ok": ok, "how": how}
    for name, v in decl.items():
        if name == "doc" or name.endswith("_note"):
            continue
        if v is False or v is None:
            out[name] = {"ok": False, "how": "项目声明不具备"}
        elif isinstance(v, dict):
            out[name] = {"ok": v.get("ok", True) is not False, "how": str(v.get("how") or "项目声明具备")}
        else:
            out[name] = {"ok": True, "how": v if isinstance(v, str) else "项目声明具备"}
    return out


def unmet(needs, avail):
    """用例的 needs 里当前不具备的 → [{need, cap, label, fix}]；全具备返回 []。"""
    out = []
    for n in needs or []:
        name, arg = cap_of(n)
        if not name:
            continue
        a = avail.get(name)
        if a and a["ok"]:
            continue
        c = CAPS.get(name) or CAPS["manual"]
        out.append({"need": str(n), "cap": name if name in CAPS else "manual",
                    "label": c["label"] + (f"（{arg}）" if arg else "" if name in CAPS else f"（{n}）"), "fix": c["fix"]})
    return out


def how(needs, avail):
    """用例 needs 里已具备的能力怎么用 → {need: how}，给测试 AI 照着做。"""
    out = {}
    for n in needs or []:
        name, _ = cap_of(n)
        a = avail.get(name)
        if a and a["ok"] and a["how"]:
            out[str(n)] = a["how"]
    return out


def manual_text(un):
    return "转人工：需要 " + "、".join(x["label"] for x in un)


def guide():
    """给写情报的 AI：needs 能填什么。"""
    return "；".join(f"{k}（{v['label']}）" for k, v in CAPS.items())
