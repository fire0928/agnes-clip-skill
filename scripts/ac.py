#!/usr/bin/env python3
"""
ac.py — Agnes Clip Pipeline
用 Agnes 云端算力，把一句话创意全自动做成一条竖屏长视频：
剧本分镜 → 角色定妆图 → 道具图 → 逐镜首帧 → 批量出视频 → 拼接成片。

零第三方依赖：Python 标准库 + ffmpeg（图片裁切、拼接、混音）。
ffmpeg 未装时自动尝试 imageio-ffmpeg 提供的静态二进制。

命令：
  ac.py init <dir> [--title 标题]
  ac.py story <dir> --idea "一句话创意" [--shots 10] [--seconds 8]
  ac.py char-gen <dir> --name hero [--desc "..."] [--tri] [--card-style sheets|turnaround] [--channel agnes|gpt-image|banana] [--force]
  ac.py char-add <dir> <photo.jpg> --name hero
  ac.py views <dir> [--name hero]
  ac.py cast <dir> [list|init|push] [--name girl] [--all]
  ac.py episode-new <第1集目录> --name ep02 --title "第二集"
  ac.py prop-gen <dir> --name sword [--desc "..."] [--force]
  ac.py scene-gen <dir> [--force]
  ac.py frame <dir> [--only S01] [--force] [--dry-run | --plan plan.json]
  ac.py frame-import <dir> S01 <image> [--force]
  ac.py video <dir> [--only S01] [--wait] [--force] [--allow-paid]
  ac.py fetch <dir>
  ac.py recall <dir> --from <旧集> --shot S03
  ac.py seam <dir>
  ac.py voice <dir> [--force] [--no-fit]
  ac.py music <dir> [--duration 101] [--caption "..."] [--lyrics "..."] [--provider comfyui|volc] [--force]
  ac.py sfx <dir> [--into out/final.mp4]
  ac.py assemble <dir> [--subs] [--voice]
  ac.py auto <dir> --idea "一句话创意" [--shots 10] [--only-first]
  ac.py audit <dir>
  ac.py status <dir>
  ac.py pick-image <dir> [--channel agnes|gpt-image|banana]
  ac.py config-ui
  ac.py music-ui <dir>
  ac.py setup --agnes-key ...
"""
import argparse
import base64
import io
import json
import math
import hashlib
import hmac
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import region_lock
import web_guard  # noqa: E402  本地 HTTP 服务的跨站请求防护


def _fix_console_encoding():
    """🔴 v2.0.0：控制台编码兜底。

    Windows 的 cmd.exe 默认 GBK（936），而本 skill 大量用 🔴 ✅ ❌ ⚠ ▸ 等符号
    做标记和提示。这些字符 GBK 编不了，一旦 print 就会抛
    `UnicodeEncodeError: 'gbk' codec can't encode character '\\U0001f534'`，
    **整个脚本当场崩掉** —— 而且崩的地方往往跟真正的错误毫无关系，
    排查起来非常误导。

    这里把 stdout/stderr 切到 UTF-8 并对无法编码的字符降级处理，
    保证「提示信息本身永远不会成为崩溃原因」。
    """
    for name in ("stdout", "stderr"):
        s = getattr(sys, name, None)
        if s is None:
            continue
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


_fix_console_encoding()

# 部分中转网关用 Cloudflare 拦 python-urllib 默认 UA，会 403 / 读超时。
BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")

# Cloudflare 的 1010 = "浏览器签名不符"。光改 User-Agent 不够，
# 还得把 Accept / Accept-Language / Sec-Ch-Ua 这些头一起带上，才像真浏览器。
# Origin / Referer 会在 _browser_headers() 里按实际目标域名覆盖，这里的值只是兜底。
BROWSER_HEADERS = {
    "User-Agent": BROWSER_UA,
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Accept-Encoding": "identity",
    "Cache-Control": "no-cache",
    "Pragma": "no-cache",
    "Sec-Ch-Ua": '"Chromium";v="124", "Google Chrome";v="124", "Not-A.Brand";v="99"',
    "Sec-Ch-Ua-Mobile": "?0",
    "Sec-Ch-Ua-Platform": '"Windows"',
    "Sec-Fetch-Dest": "empty",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Site": "same-origin",
    "Origin": "https://apihub.agnes-ai.cn",
    "Referer": "https://apihub.agnes-ai.cn/",
}

if sys.platform == "win32":
    for _s in (sys.stdout, sys.stderr):
        try:
            _s.reconfigure(encoding="utf-8")
        except Exception:
            pass

# ----------------------------------------------------------------------------- constants

PROJECT_DIRS = [
    "script",
    "assets/characters",
    "assets/props",
    "assets/scenes",
    "frames",
    "clips",
    "audio",
    "out",
]

DEFAULT_AGNES = {
    "endpoint": "https://apihub.agnes-ai.cn/v1",
    "key": "",
    # 可选：视频专用通道（独立 key / 独立入口），只用于 /videos 与轮询；
    # 图片、剧本仍然走上面的 endpoint + key。
    "video_endpoint": "",
    "video_key": "",
    "video_model": "agnes-video-2.5-flash",
    "image_model": "agnes-image-2.5-flash",
    "text_model": "agnes-2.5-flash",
    "image_size": "2K",
    "image_ratio": "9:16",
    "seconds": "8",
    "aspect_ratio": "9:16",
    "jobs": 3,
    "poll_interval": 30.0,
    "timeout": 7200,
    "submit_attempts": 3,
    "submit_rounds": 40,
    # 可选：把首帧上传公网并输出 URL 的 shell 命令，{file} 为本地路径。
    # 留空 = 直接提交 base64 data URI（2.5 flash 实测接受）。
    "frame_upload": "",
}

DEFAULT_MUSIC = {
    # 可选配乐：两条通道，provider 决定走哪条。
    #   comfyui = 本地/远程 ComfyUI + MiniMax Music3（有显卡时用，不花钱）
    #   volc    = 火山引擎 AI 音乐生成（豆包音乐模型，按时长计费，无卡也能跑）
    "provider": "comfyui",
    "endpoint": "",
    "auth": "",
    "unet": "minimax_music3_dit_int8_convrot.safetensors",
    "clip": "minimax_music3_text_encoder_pruned_int8_convrot.safetensors",
    "vae": "minimax_music3_dav.safetensors",
    "steps": 28,
    "cfg": 1.8,
    "duration": 100,
    "caption": "Cinematic instrumental score, warm strings and soft piano, gentle percussion, emotional and healing, 70 BPM",
    # 火山引擎「AI 音乐生成」（豆包音乐模型）OpenAPI
    "volc": {
        "ak": "",
        "sk": "",
        # GenBGMForTime = 按时长后付费；GenBGM = 套餐包。两个入口不互通，默认走后付费。
        "action": "GenBGMForTime",
        "api_version": "2024-08-12",
        "model_version": "v5.0",
        "region": "cn-beijing",
        "service": "imagination",
        "host": "open.volcengineapi.com",
        # 纯音乐单次官方上限 60 秒，超长自动分段生成再交叉淡化拼接
        "chunk_max": 60,
        "poll_interval": 8,
        "timeout": 900,
        "rewrite": False,
    },
}

DEFAULT_VOICES = {
    # 每个角色一种音色；default 兜底，VO 是画外旁白
    "default": "zh-CN-XiaoxiaoNeural",
    "VO": "zh-CN-YunxiNeural",
    "rate": "+0%",
    "volume": 1.6,
    # TTS 通道：edge（免费，只能念稿）/ doubao（豆包 Seed-Audio，有情绪和停顿）
    "provider": "edge",
    # ffmpeg 后处理链（房间感 / 压缩 / 去齿音），可留空
    "postfilter": "",
    # 豆包通道参数（provider=doubao 时才用到）
    "doubao": {
        "endpoint": "https://openspeech.bytedance.com/api/v3/tts/create",
        "key": "",
        "model": "seed-audio-1.0",
        # 用一句自然语言描述角色与情绪，模型自己决定停顿和语气
        "style": "",
        # 一定要写，否则模型可能自己加音效或配乐
        "tail": "只有她的人声，不要背景音效，不要音乐，不要任何其他声音。",
        "speech_rate": 0,
        # 超过这个秒数的空白会被压掉（**别设太小**，轻声气声会被切没）
        "trim_pause": 0.45,
    },
}

DEFAULT_IMAGE = {
    # 出图通道：agnes（默认，稳）/ gpt-image / openai（OpenAI 兼容中转）/ banana（Gemini 原生）
    "provider": "agnes",
    # gpt-image / openai 通道
    "endpoint": "",
    "key": "",
    "model": "gpt-image-2.5",
    # banana 通道（Gemini 原生协议，服装/道具/手部细节最听话）
    # 端点留空：使用者自己在配置页填自己的中转地址（各家网关不同）。
    "banana": {
        "endpoint": "",
        "key": "",
        "model": "nano-banana-pro",
        "image_size": "2K",
    },
}

DEFAULT_TEXT = {
    # workbuddy = 用当前 WorkBuddy 会话模型写剧本（不调用外部 API，不需要 key）
    # api      = 调用外部 OpenAI 兼容文本接口
    "provider": "workbuddy",
    "endpoint": "",
    "key": "",
    "model": "",
}

DEFAULT_VIDEO_CH = {
    # 视频通道（可以独立于图片/文本）：Agnes 免费 / Agnes 付费 / 火山引擎 Ark（Seedance）/ 自定义 OpenAI Videos
    "endpoint": "",
    "key": "",
    "model": "",
    "jobs": 3,
    "poll_interval": 30.0,
    # 多档通道：订阅额度 → 免费额度 → 按量付费，能白嫖就白嫖，排不上才花钱。
    # 支持 Agnes 和 Ark（火山引擎 Seedance）两种 provider，档里写 provider:"ark"
    # 或 model 以 ep-/cgt- 开头即自动识别。Ark 档 24h key 过期后全档 401。
    # [{"name":"档位名","endpoint":"...","key":"...","model":"...","provider":"ark|agnes"}]
    "tiers": [],
    # 分档并行配额：{"0": 3, "2": 3} = 第1档3路 + 第3档3路同时跑
    # 🔴 Ark（Seedance 2.5）单账号并发 = 1（平台硬约束，个人档 3 并发是账号维度）。
    #    配 Ark 档时务必把该档 tier_slots 写 1，否则会撞 InflightBatchsizeExceeded。
    "tier_slots": {},
    # 换到付费档要不要先问一句（默认要，防止程序偷偷烧钱）
    "paid_requires_confirm": True,
    # 免费档最多试几轮就换下一档
    "free_tier_max_attempts": 1,
    # Ark（火山引擎）默认参数，档里可覆盖
    "ark": {
        "endpoint": "https://ark.cn-beijing.volces.com/api/v3",
        "key": "",
        "model": "ep-20261106154430-877sp",   # Seedance 2.5
        "ratio": "adaptive",                    # 带首帧必须 adaptive
        "resolution": "720p",
        "generate_audio": True,
        "watermark": False,
    },
}

DEFAULT_CFG = {
    "title": "untitled",
    "ffmpeg": "ffmpeg",
    "text": DEFAULT_TEXT,
    "image": DEFAULT_IMAGE,
    "video": DEFAULT_VIDEO_CH,
    "agnes": DEFAULT_AGNES,
    "music": DEFAULT_MUSIC,
    "voices": DEFAULT_VOICES,
}

# 本 skill 自己的凭据文件，与 ai-video-pipeline 完全隔离
GLOBAL_CFG_PATH = os.path.join(os.path.expanduser("~"), ".workbuddy", "agnes-clip.json")

# ffmpeg 默认超时（秒）。跑完一整集合成也就几分钟，30 分钟足够宽裕；
# 超时说明卡死了（读不到输入 / 滤镜死循环 / 磁盘满），必须中止而不是永远挂着。
FF_TIMEOUT = 1800

# aspect_ratio -> 首帧裁切尺寸（与 Agnes 输出一致的比例）
RATIO_SIZE = {
    "9:16": (720, 1280),
    "16:9": (1280, 704),
    "1:1": (720, 720),
    "4:3": (960, 720),
    "3:4": (720, 960),
    "21:9": (1680, 720),
}

# 成片实际像素（字幕坐标系用）
OUT_SIZE = {
    "9:16": (704, 1280),
    "16:9": (1280, 704),
    "1:1": (720, 720),
    "4:3": (960, 720),
    "3:4": (720, 960),
    "21:9": (1680, 720),
}

# 人物外观硬约束：名字里带英文时，模型容易把人做成欧美人，必须每次强调
EAST_ASIAN = (" All characters are East Asian Chinese with East Asian facial features, "
              "black hair, dark eyes and natural East Asian skin tones.")

# 🔴 拟人动物项目（猫哥这种 3D 动漫短剧）不能加上面那句——
# 「东亚人面部特征、黑色头发、人类肤色」会把猫拉回人样，长出人类五官。
# 项目 project.json 写 "character_type": "anthropomorphic_animal" 时改用这一句。
ANTHROPOMORPHIC = (" Most characters are anthropomorphic animals with animal faces, fur, muzzles, "
                    "paws and tails, standing and walking upright on two legs like people. "
                    "A character explicitly described as a human being is a real human with human skin, "
                    "human face and human hands, living among the animal neighbours — "
                    "keep the two kinds of character visually distinct and never turn a human "
                    "into an animal or an animal into a human.")

# 拟人动物项目的整体渲染风格锚：动物城（Zootopia）级 3D 动画。
ANIMAL_RENDER_ANCHOR = (
    "High-end 3D animated feature film style, Zootopia-quality anthropomorphic animal animation, "
    "soft subsurface-scattering fur shading, large expressive glossy eyes with catchlights, "
    "stylized but believable proportions, cinematic lighting, high detail. "
)

# 场景板也要用同一套渲染风格，否则场景板是实拍风、人物是 3D 动漫风，拼不上。
ANIMAL_SCENE_ANCHOR = (
    "High-end 3D animated feature film style, Zootopia-quality environment design, "
    "stylized realistic set with soft volumetric light, cinematic lighting, high detail. "
)


def character_type_clause(cfg, paths=None):
    """按项目配置返回角色外观硬约束句。

    默认（没配 character_type）= EAST_ASIAN，人类项目行为完全不变。
    配了 "anthropomorphic_animal" = 动物句，防止人被拉成猫/猫被拉成人。
    """
    cfg = cfg or {}
    ct = (cfg.get("character_type") or "human").strip().lower()
    root = (paths or {}).get("root") or (paths or {}).get("proj") or "."
    pconf_path = os.path.join(root, "project.json")
    if os.path.exists(pconf_path):
        try:
            pconf = load_json(pconf_path) or {}
        except Exception:
            pconf = {}
        ct = (pconf.get("character_type") or ct).strip().lower()
    return ANTHROPOMORPHIC if ct in ("anthropomorphic_animal", "animal", "anthropomorphic") else EAST_ASIAN


def is_animal_project(cfg, paths=None):
    """是否是拟人动物项目（决定用哪套渲染风格锚）。"""
    cfg = cfg or {}
    root = (paths or {}).get("root") or (paths or {}).get("proj") or "."
    pconf_path = os.path.join(root, "project.json")
    ct = (cfg.get("character_type") or "human").strip().lower()
    if os.path.exists(pconf_path):
        try:
            pconf = load_json(pconf_path) or {}
        except Exception:
            pconf = {}
        ct = (pconf.get("character_type") or ct).strip().lower()
    return ct in ("anthropomorphic_animal", "animal", "anthropomorphic")

# 场景风格锚：默认只保留「这是真实中国场景」这一层，不预设具体店铺类型。
# 老版本这里硬编码了「中式老街面馆」，导致非面馆项目（公寓/咖啡店/公交站）都被喂进面馆陈设，
# 是「画面里凭空多出不属于本片的道具」最常见的一个根因。
CN_SHOP_ANCHOR = region_lock.CN_SHOP_ANCHOR

# 室外街道的地域锁定。
#
# ⚠ 关键：**这里必须全用正向描述，不能写排除项**。
# 扩散模型读不懂否定 —— 实测写了 "no wooden machiya townhouses" 之后，
# 出来的还是日式町屋，而且 "machiya" 这个词本身会激活町屋概念（越禁越来）。
# 正确做法是把想要的画面说清楚，一个负面词都不提。
# 用户级记忆里那条「拒绝日式视觉风格」也说了：负面约束对扩散模型无效。
CN_STREET_ANCHOR = region_lock.CN_STREET_ANCHOR

# 需要特定场景气质时，在 project.json 写 "scene_anchor": "<preset 名>" 或直接写整句英文
SCENE_ANCHOR_PRESETS = region_lock.SCENE_ANCHOR_PRESETS


def scene_anchor(cfg, paths=None, shot=None):
    """场景风格锚：项目 project.json 的 scene_anchor > 全局配置 > 按场景类型自动选。

    委托给 region_lock（两个 skill 共用同一套实现，避免两边规则漂移）。

    自动选的理由：**室外的默认先验是日式**（町屋+灯笼），室内的排除词才管用。
    实测写 "An old city street corner at dusk"，模型直接给了日式町屋 ——
    因为没告诉它这是中国现代城市。所以室外一律用 CN_STREET_ANCHOR。
    """
    return region_lock.scene_anchor(cfg, paths, shot)


# 判定室外/街道的关键词（中日文都认）
# 判定室内的关键词




# 🔴 2026-11-12 补定义：这两个常量以前**只被使用、从未定义**。
#    触发条件很隐蔽 —— 镜头表里每个场景都写了 scene.set 就永远碰不到，
#    只要有一个场景漏写，scene-gen 和 story 就会直接 NameError 崩掉。
#    （老版本一路带着这个雷没被发现，因为大家的镜头表都写全了 set。）
#    scene.set 用中文写，和项目里的写法一致（会被拼成「这间屋子里有……」的提示词）。
DEFAULT_SCENE_SET = []
NOODLE_SCENE_SET = [
    "红纸灯笼",
    "墙上手写菜单牌",
    "不锈钢灶台与一口大汤锅",
    "长条木柜台与几张方木桌木凳",
    "一摞白瓷面碗",
]


def scene_set_for(place, slug=""):
    """没写 scene.set 时的兜底：地点是面馆才套面馆清单，其它场景一律留空。"""
    hay = "%s %s" % (place or "", slug or "")
    if any(k in hay for k in ("面馆", "面店", "面摊", "noodle")):
        return NOODLE_SCENE_SET
    return DEFAULT_SCENE_SET

# 机位兜底描述
DEFAULT_ANGLES = {
    "wide": "wide establishing view from just inside the entrance, looking down the shop toward the counter",
    "counter": "camera behind the counter looking across it at the dining tables",
    "table": "camera across the window-side table, facing the seat by the window",
    "door": "camera on the street looking through the open doorway into the shop",
}


def deep_merge(base, override):
    out = dict(base)
    for k, v in (override or {}).items():
        if isinstance(v, str) and v == "" and out.get(k):
            continue
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_global_cfg():
    if os.path.exists(GLOBAL_CFG_PATH):
        try:
            return load_json(GLOBAL_CFG_PATH)
        except Exception as e:
            die("全局配置文件损坏: %s (%s)" % (GLOBAL_CFG_PATH, e))
    return {}


# ----------------------------------------------------------------------------- helpers

def die(msg, code=1):
    print("[ERROR] " + msg, file=sys.stderr)
    sys.exit(code)


def info(msg):
    print("[ac] " + msg, flush=True)


def warn(msg):
    print("[warn] " + msg, flush=True)


def load_json(path, default=None):
    if not os.path.exists(path):
        if default is None:
            die("文件不存在: " + path)
        return default
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def save_json(path, obj):
    """写 JSON。**原子写**：先写同目录临时文件，再 os.replace 覆盖。

    🔴 v2.0.0：原来直接 open(path, "w") 覆盖写。中途崩溃（断电、Ctrl+C、
    磁盘满）会留下**半截 JSON**，下次读就是「配置文件损坏」——
    凭据文件（~/.workbuddy/agnes-clip.json）损坏 = 用户的 key 全丢，
    镜头表损坏 = 整集剧本没了。原子写保证要么完整、要么还是原来那份。
    """
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".tmp_", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def project_paths(root):
    # root 绝对化：后续有些步骤会切 cwd 执行 ffmpeg（如 assemble 的 render 用
    # cwd=paths["out"]），相对路径在换了工作目录后就指错文件了。
    root = os.path.abspath(root)
    return {
        "root": root,
        "config": os.path.join(root, "project.json"),
        "shots": os.path.join(root, "script", "shots.json"),
        "story": os.path.join(root, "script", "story.md"),
        "frames": os.path.join(root, "frames"),
        "clips": os.path.join(root, "clips"),
        "audio": os.path.join(root, "audio"),
        "out": os.path.join(root, "out"),
        "chars": os.path.join(root, "assets", "characters"),
        "props": os.path.join(root, "assets", "props"),
        "scenes": os.path.join(root, "assets", "scenes"),
        # 共享角色库：同一系列多集共用一套脸。project.json 里写 cast_dir 才有值。
        "cast": None,
    }


def load_project(root):
    paths = project_paths(root)
    if not os.path.exists(paths["config"]):
        die("不是有效项目目录（缺 project.json）: " + root)
    proj = load_json(paths["config"])
    # cast_dir 支持相对（相对项目根）与绝对路径；只有库目录真实存在才启用，
    # 否则静默回落成「各自项目内一套角色」，不影响老项目。
    cd = (proj.get("cast_dir") or "").strip()
    if cd:
        full = cd if os.path.isabs(cd) else os.path.normpath(os.path.join(root, cd))
        if os.path.isdir(full):
            paths["cast"] = full
    merged = deep_merge(DEFAULT_CFG, load_global_cfg())
    merged = deep_merge(merged, proj)
    if not merged["agnes"].get("key"):
        merged["agnes"]["key"] = os.environ.get("AGNES_API_KEY", "")
    return merged, paths


def char_dir(paths, name):
    """角色资产目录：本集内优先，其次共享角色库。

    读取一律走这里，写入（char-gen / char-add）写本集目录。
    这样第 2 集开头就能直接复用第 1 集锁好的 face_ref，不用重新生成、脸也不会变。
    """
    local = os.path.join(paths["chars"], name)
    if os.path.exists(os.path.join(local, "face_ref.jpg")):
        return local
    lib = paths.get("cast")
    if lib:
        shared = os.path.join(lib, name)
        if os.path.exists(os.path.join(shared, "face_ref.jpg")):
            return shared
    return local


def all_char_names(paths):
    """本集 + 共享库的全部角色名（去重排序）。"""
    names = set()
    for d in (paths.get("chars"), paths.get("cast")):
        if d and os.path.isdir(d):
            for n in os.listdir(d):
                if os.path.isdir(os.path.join(d, n)):
                    names.add(n)
    return sorted(names)


def _cast_char_dirs(paths):
    """角色资产可能存放的目录（共享角色库 + 本集）。"""
    out = []
    for d in (paths.get("cast"), paths.get("chars")):
        if d and os.path.isdir(d) and d not in out:
            out.append(d)
    return out


def require_agnes_creds(cfg):
    a = cfg.get("agnes") or {}
    if not a.get("endpoint"):
        die("未配置 Agnes 端点。运行: ac.py setup --agnes-endpoint https://apihub.agnes-ai.cn/v1")
    if not a.get("key"):
        die("未配置 Agnes key。运行: ac.py setup --agnes-key <key>，或设置环境变量 AGNES_API_KEY")


def require_video_agnes_creds(cfg):
    """视频可以走独立 key / 独立入口；没有配置则回落到主 key。"""
    a = cfg.get("agnes") or {}
    if not (a.get("video_endpoint") or a.get("endpoint")):
        die("未配置视频端点。运行: ac.py setup --agnes-video-endpoint <url>")
    if not (a.get("video_key") or a.get("key")):
        die("未配置视频 key。运行: ac.py setup --agnes-video-key <key>")


# ----------------------------------------------------------------------------- ffmpeg

def have_ffmpeg(cfg):
    candidates = [cfg.get("ffmpeg") or "ffmpeg"]
    try:
        import imageio_ffmpeg
        candidates.append(imageio_ffmpeg.get_ffmpeg_exe())
    except Exception:
        pass
    # 🔴 兜底：本机 PATH 里没有 ffmpeg，3.13 环境也没装 imageio_ffmpeg，
    #    但 WorkBuddy 自带的 envs/default 里有 —— 不兜底的话 seam/assemble 会
    #    崩在 subprocess 拿到 None（ep08 踩过）。
    try:
        import glob as _glob
        for _pat in (os.path.expanduser(
                         "~/.workbuddy/binaries/python/envs/*/Lib/site-packages/"
                         "imageio_ffmpeg/binaries/ffmpeg*.exe"),
                     os.path.expanduser(
                         "~/.workbuddy/binaries/python/envs/*/lib/python*/site-packages/"
                         "imageio_ffmpeg/binaries/ffmpeg*")):
            candidates.extend(sorted(_glob.glob(_pat), reverse=True))
    except Exception:
        pass
    for exe in candidates:
        if not exe:
            continue
        try:
            subprocess.run([exe, "-version"], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=20)
            return exe
        except Exception:
            continue
    return None


def ff_run(exe, args, check=True, cwd=None, timeout=None):
    """跑 ffmpeg。

    🔴 v2.0.0：加超时。ffmpeg 偶尔会挂死（读网络路径、滤镜死循环、
    磁盘满时卡在写输出），没有 timeout 就是整个流程永久卡住，
    用户的终端看上去像"死机了"，只能强杀。
    默认 1800 秒（30 分钟）足够跑完一整集；重的合成步骤可以显式传更大的值。
    """
    cmd = [exe] + args
    try:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           cwd=cwd, timeout=(timeout or FF_TIMEOUT))
    except subprocess.TimeoutExpired:
        die("ffmpeg 超时（%d 秒）被中止：%s\n"
            "多半是输入文件读不到、滤镜卡死或磁盘满了。"
            % (timeout or FF_TIMEOUT, " ".join(cmd[:12]) + " ..."))
    if check and p.returncode != 0:
        die("ffmpeg 失败: %s\n%s" % (" ".join(cmd), p.stderr.decode("utf-8", "ignore")[-1500:]))
    return p


def ff_crop_to(w, h, src, dst, exe, single_frame=False):
    vf = ("scale=%d:%d:force_original_aspect_ratio=increase,crop=%d:%d,setsar=1" % (w, h, w, h))
    args = ["-y", "-loglevel", "error", "-i", src, "-vf", vf, "-q:v", "2"]
    if single_frame:
        args.extend(["-frames:v", "1"])
    ff_run(exe, args + [dst])


def ff_duration(path, exe):
    p = ff_run(exe, ["-i", path], check=False)
    txt = p.stderr.decode("utf-8", "ignore")
    for line in txt.splitlines():
        line = line.strip()
        if line.startswith("Duration:"):
            hms = line.split("Duration:")[1].split(",")[0].strip()
            h, m, s = hms.split(":")
            return int(h) * 3600 + int(m) * 60 + float(s)
    return 0.0


def ff_has_audio(path, exe):
    p = ff_run(exe, ["-i", path], check=False)
    return "Audio:" in p.stderr.decode("utf-8", "ignore")


def ff_size(path, exe):
    """返回 (w, h)；取不到返回 None。

    不同模型/不同通道出的竖屏尺寸会不一样：agnes-video-2.5-flash 是 704x1280，
    付费版 agnes-video-2.5 是 720x1280。混着拼的时候 xfade 会因为尺寸不一致直接失败。
    """
    p = ff_run(exe, ["-i", path], check=False)
    txt = p.stderr.decode("utf-8", "ignore")
    for line in txt.splitlines():
        if "Video:" in line:
            m = re.search(r"(\d{2,5})x(\d{2,5})", line)
            if m:
                return int(m.group(1)), int(m.group(2))
    return None


def ff_lufs(path, exe):
    """返回 (integrated_lufs, true_peak_dbtp)；测不到返回 (None, None)。"""
    p = ff_run(exe, ["-hide_banner", "-i", path,
                     "-af", "loudnorm=print_format=json", "-f", "null", "-"],
                check=False)
    txt = p.stderr.decode("utf-8", "ignore")
    m = re.findall(r'"input_i"\s*:\s*"(-?[\d.]+)"', txt)
    t = re.findall(r'"input_tp"\s*:\s*"(-?[\d.]+)"', txt)
    if not m:
        return None, None
    return float(m[-1]), (float(t[-1]) if t else None)


def normalize_loudness(path, exe, target=-16.0, ceiling=-1.5):
    """把成片整体提到 target LUFS（静态增益 + 峰值保护），视频流直接 copy。

    对白片常见坑：TTS 每条都按 -23 LUFS 归过，混完整体只有 -24 左右，
    手机外放听起来闷、小。这里统一抬到 -16（抖音/B站/视频号的常见基准）。
    """
    cur, tp = ff_lufs(path, exe)
    if cur is None:
        warn("测不到响度，跳过响度归一")
        return
    gain = target - cur
    # 不要因为峰值已经很高就把增益压回去——那会得到"又小声又顶着"的结果。
    # 增益照给，峰交给 limiter 兜（对话片偶尔限掉一点峰，听不出来）。
    if gain > 6.0:
        gain = 6.0
    # 🔴 负增益（成片偏响）也要处理：原声模式下模型人声给到 1.0，
    #    混完常常 -10 LUFS 上下，比 -16 响一大截，手机外放刺耳。
    #    以前这里直接 return，成片就带着过响的响度交付了。
    if -0.5 < gain < 0.5:
        info("响度 %.1f LUFS（峰值 %s dBTP），不再调整" % (cur, tp))
        return
    tmp = path + ".norm.mp4"
    af = "volume=%.2fdB" % gain
    if tp is not None and tp + gain > ceiling - 0.3:
        af += ",alimiter=limit=%.3f:level=disabled" % (10 ** (ceiling / 20.0))
    ff_run(exe, ["-y", "-loglevel", "error", "-i", path, "-c:v", "copy",
                 "-af", af, "-c:a", "aac", "-b:a", "192k",
                 "-movflags", "+faststart", tmp])
    os.replace(tmp, path)
    info("响度 %.1f → %.1f LUFS（+%.1f dB，峰值 %s dBTP）"
         % (cur, cur + gain, gain, tp))


def save_image_bytes(raw, dst, exe=None):
    """Agnes 生图返回 PNG；目标名 .jpg 时用 ffmpeg 转码。"""
    is_png = raw[:8] == b"\x89PNG\r\n\x1a\n"
    if is_png and dst.lower().endswith((".jpg", ".jpeg")) and exe:
        tmp = dst + ".png"
        with open(tmp, "wb") as f:
            f.write(raw)
        ff_run(exe, ["-y", "-loglevel", "error", "-i", tmp, "-q:v", "2", dst])
        # ⚠️ 删临时文件失败**绝不能中断出图**：某些环境下 os.remove 会被系统的
        # 回收站机制拦截并抛 OSError（SHFileOperationW 失败 0x2），
        # 结果图已经写好了，却因为删不掉一个 .png 而整批任务崩掉。
        # 残留一个临时 png 无害，让它留在 frames/ 里即可。
        try:
            os.remove(tmp)
        except OSError:
            pass
        return
    os.makedirs(os.path.dirname(os.path.abspath(dst)), exist_ok=True)
    with open(dst, "wb") as f:
        f.write(raw)


# ----------------------------------------------------------------------------- http

def http_json(url, payload=None, headers=None, method=None, timeout=300):
    data = None
    hdrs = dict(headers or {})
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method or ("POST" if data else "GET"))
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def http_bytes(url, timeout=600, headers=None):
    req = urllib.request.Request(url, headers=dict(headers or {}))
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def download_file(url, dst, timeout=600):
    raw = http_bytes(url, timeout=timeout)
    os.makedirs(os.path.dirname(os.path.abspath(dst)), exist_ok=True)
    with open(dst, "wb") as f:
        f.write(raw)
    return len(raw)


def file_to_data_uri(path):
    with open(path, "rb") as f:
        raw = f.read()
    mime = "image/png" if raw[:4] == b"\x89PNG" else "image/jpeg"
    return "data:%s;base64,%s" % (mime, base64.b64encode(raw).decode("ascii"))


# ----------------------------------------------------------------------------- agnes core

def agnes_headers(cfg, kind="text"):
    """kind=video 时优先用视频通道 key；图片/剧本永远走主 key。"""
    a = cfg["agnes"]
    key = a.get("key") or ""
    if kind == "video":
        key = (cfg.get("video") or {}).get("key") or a.get("video_key") or key
    return {"Authorization": "Bearer " + key}


def agnes_video_base(cfg):
    a = cfg["agnes"]
    return ((cfg.get("video") or {}).get("endpoint")
            or a.get("video_endpoint") or a.get("endpoint") or "").rstrip("/")


def agnes_host(cfg):
    """轮询接口挂在域名根下（/agnesapi），不在 /v1 下面。"""
    host = agnes_video_base(cfg)
    if host.endswith("/v1"):
        host = host[:-3]
    return host


def video_model(cfg):
    return ((cfg.get("video") or {}).get("model")
            or cfg["agnes"].get("video_model") or "agnes-video-2.5-flash")


def video_jobs(cfg):
    v = cfg.get("video") or {}
    return max(1, int(v.get("jobs") or cfg["agnes"].get("jobs", 3)))


# ---- 视频通道优先级链 ---------------------------------------------------------
# 一个账号可能同时有：订阅额度、国内免费额度、按量付费。开一个片时当然先用不花钱的。
# video.tiers 按顺序排，一档一个 {name, endpoint, key, model}；
# 提交遇到队列满就顺延到下一档，成功后就记住这一档，后面的镜头都走它。
_VIDEO_TIER = {"idx": 0}


def video_tier_list(cfg):
    v = cfg.get("video") or {}
    raw = v.get("tiers") or cfg.get("video_tiers") or []
    ark_top = v.get("ark") or {}
    out = []
    for i, t in enumerate(raw):
        provider = str(t.get("provider") or "").strip().lower()
        key = str(t.get("key") or t.get("api_key") or "").strip()
        # 🔴 Ark 档允许不写 key：回落到 video.ark 块的凭据。
        #    这样项目文件里不必落密钥，全局 ark 块统一管凭据（2026-11-13）。
        if not key and provider == "ark":
            key = str(ark_top.get("key") or ark_top.get("api_key") or "").strip()
        if not key:
            # Ark 通道也允许 ak+sk 组合；只要有一个凭据就保留
            if not (str(t.get("ak") or "").strip() and str(t.get("sk") or "").strip()):
                continue
        d = {
            "name": t.get("name") or t.get("model") or "tier",
            "endpoint": (t.get("endpoint") or "").rstrip("/"),
            "key": key,
            "model": t.get("model") or "agnes-video-2.5-flash",
            "provider": provider,
            "_idx": i,
            # 保留 ak/sk 供 Ark 使用
            "ak": t.get("ak") or "",
            "sk": t.get("sk") or "",
        }
        # 🔴 保留 Ark 档级覆盖字段。之前这里只留 name/endpoint/key/model，
        #    把档里写的 ratio / resolution / generate_audio / watermark 全丢了，
        #    档级配置形同虚设，一律回落到顶层 video.ark 块（2026-11-13）。
        for k in ("ratio", "resolution", "generate_audio", "watermark",
                  "concurrency", "api_version"):
            if t.get(k) not in (None, ""):
                d[k] = t[k]
        out.append(d)
    return out


def _log_api_error(where, raw):
    """把通道返回的原文完整记下来（不截断）。

    🔴 用户要拿这个去找 Agnes 客服。以前只 print 前 80 个字符，
       一个 "You have used up today's video generati" 根本没法沟通（2026-10-31）。
       现在统一写到 ~/.workbuddy/agnes-clip-errors.log，完整 JSON 原文 + 时间 + 档位名。
    """
    try:
        p = os.path.expanduser("~/.workbuddy/agnes-clip-errors.log")
        with io.open(p, "a", encoding="utf-8") as f:
            f.write("[%s] %s\n%s\n\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), where, raw))
    except Exception:
        pass


def _tier_at(cfg, idx):
    tiers = video_tier_list(cfg)
    if tiers and idx is not None and 0 <= int(idx) < len(tiers):
        return tiers[int(idx)]
    return None


def _tier_base(cfg, tier):
    return ((tier or {}).get("endpoint") or agnes_video_base(cfg)).rstrip("/")


def _tier_headers(tier, cfg=None):
    if tier:
        return {"Authorization": "Bearer " + tier["key"]}
    return agnes_headers(cfg, "video")


def _tier_model(cfg, tier):
    return ((tier or {}).get("model") or video_model(cfg))


def video_poll(cfg):
    v = cfg.get("video") or {}
    return max(5.0, float(v.get("poll_interval") or cfg["agnes"].get("poll_interval", 30.0)))


def agnes_text(cfg, messages, temperature=0.7, timeout=300, max_tokens=8000):
    a = cfg["agnes"]
    payload = {
        "model": a.get("text_model", "agnes-2.5-flash"),
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    d = http_json(a["endpoint"].rstrip("/") + "/chat/completions", payload,
                  headers=agnes_headers(cfg), timeout=timeout)
    try:
        return d["choices"][0]["message"]["content"]
    except Exception:
        die("Agnes 文本返回格式异常: " + json.dumps(d, ensure_ascii=False)[:500])


# 支持的出图通道。角色卡的 face_ref 与 char_card 必须同通道，否则会串脸。
IMAGE_CHANNELS = {"agnes", "gpt-image", "openai", "banana", "nano-banana", "gemini"}


def image_channel(cfg, paths=None):
    """本项目实际用哪条出图通道。

    优先级：项目 project.json 的 image_channel > 全局 image.provider > agnes。
    项目级选择让同一个 skill 能同时跑不同通道的项目，不用反复改全局配置。
    """
    ch = ((cfg.get("image") or {}).get("provider") or "agnes").strip() or "agnes"
    if ch not in IMAGE_CHANNELS:
        ch = "agnes"
    if paths:
        try:
            pj = load_json(os.path.join(paths.get("root", ""), "project.json"), {})
            proj = (pj.get("image_channel") or "").strip()
            if proj:
                ch = proj
        except Exception:
            pass
    return ch


def check_channel_ready(cfg, ch):
    """选中的出图通道是否配好了。**没配好就明确报错**，别偷偷拿别的地址凑。

    踩过的坑：全局 image.provider 选了 gpt-image，但 image.endpoint / image.key 是空的，
    代码就回退到 Agnes 的地址，却发 OpenAI 格式的请求（带参考图时用 input 数组）——
    Agnes 不认这个格式，设定卡那一步就静默卡死（错误被 480s 超时吞掉）。
    """
    img = cfg.get("image") or {}
    if ch in ("agnes", "", None):
        if not (cfg.get("agnes") or {}).get("endpoint"):
            die("出图通道是 Agnes，但没配 endpoint。运行: ac.py setup --agnes-endpoint <地址>")
        return
    if ch in ("gpt-image", "openai"):
        if not img.get("endpoint"):
            die("出图通道是 GPT Image，但没配 image.endpoint。\n"
                "要么补上（ac.py setup 或 ~/.workbuddy/agnes-clip.json 里加 image.endpoint），"
                "要么把通道改回 Agnes（image.provider 设为 \"agnes\"）。")
        if not img.get("key"):
            die("出图通道是 GPT Image，但没配 image.key。")
        return
    if ch in ("banana", "nano-banana", "gemini"):
        b = cfg.get("banana") or {}
        if not b.get("key"):
            die("出图通道是 Nano Banana，但没配 banana.key。\n"
                "要么补上，要么把通道改回 Agnes（image.provider 设为 \"agnes\"）。")
        return


# 通道健康度：某个通道连续失败后先跳过它，冷却一段时间再试。
# 背景：某些中转站带参考图的请求有时挂 300s+ 没反应，
# 每次都等满超时太浪费；直接失败回退又会让第一段白跑。
_CHANNEL_HEALTH = {}          # {channel: {"fail": n, "until": ts}}
_CHANNEL_COOLDOWN = 900       # 冷却 15 分钟


def channel_is_sick(ch):
    """通道是否处于冷却期（刚失败过）。"""
    h = _CHANNEL_HEALTH.get(ch)
    if not h:
        return False
    if h.get("fail", 0) >= 2 and time.time() < h.get("until", 0):
        return True
    return False


def mark_channel_fail(ch):
    h = _CHANNEL_HEALTH.setdefault(ch, {"fail": 0, "until": 0})
    h["fail"] = h.get("fail", 0) + 1
    h["until"] = time.time() + _CHANNEL_COOLDOWN


def record_channel_fallback(paths, frm, to, reason, shot_id=None):
    """🔴 出图通道回退必须留痕（ep09 事故，2026-10-27）。

    ep09 三条渠道全挂，31 张首帧被**静默**回退到 agnes，
    整集画风从 Zootopia 卡通掉成照片写实，直到成片才发现、整集重做。

    回退本身是合理的自保，问题在于「回退了却没人知道」。
    所以每次回退都写进 <root>/qa/channel_fallback.json，
    audit 会据此报警，逼着人复查画风。
    """
    if not paths or not paths.get("root"):
        return
    try:
        qa = os.path.join(paths["root"], "qa")
        os.makedirs(qa, exist_ok=True)
        fp = os.path.join(qa, "channel_fallback.json")
        d = load_json(fp, {}) or {}
        ev = d.setdefault("events", [])
        ev.append({
            "from": frm,
            "to": to,
            "shot": shot_id,
            "reason": (reason or "")[:200],
            "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        })
        d["count"] = len(ev)
        save_json(fp, d)
    except Exception:
        pass


def mark_channel_ok(ch):
    _CHANNEL_HEALTH.pop(ch, None)


def pick_working_channel(cfg, paths, force=None):
    """挑一条现在能用、且没在冷却期的出图通道。

    顺序：指定通道 > 项目设置 > 全局设置 > 依次尝试 agnes / banana / gpt-image。
    """
    if force:
        return force
    ch = image_channel(cfg, paths)
    if not channel_is_sick(ch):
        return ch
    info("通道 %s 刚失败过，先跳过（%d 分钟后自动重试）" % (ch, _CHANNEL_COOLDOWN // 60))
    for alt in ("agnes", "banana", "gpt-image"):
        if alt == ch:
            continue
        if channel_is_sick(alt):
            continue
        try:
            check_channel_ready(cfg, alt)
        except SystemExit:
            continue
        info("改用 %s 通道" % alt)
        return alt
    return ch


def _browser_headers(endpoint=""):
    """按目标域名拼一套完整浏览器头，绕过 Cloudflare 的 1010 签名校验。"""
    h = dict(BROWSER_HEADERS)
    try:
        p = urllib.parse.urlparse(endpoint)
        if p.scheme and p.netloc:
            origin = "%s://%s" % (p.scheme, p.netloc)
            h["Origin"] = origin
            h["Referer"] = origin + "/"
    except Exception:
        pass
    return h


def gpt_image_generate(cfg, prompt, ref_paths=None, size=None, ratio=None,
                       project_paths=None, fallback=True):
    """GPT Image 通道（OpenAI 兼容 /images/generations）。

    与 Agnes 的差异：
    - 参考图走 OpenAI 的 input 数组，元素是 {image_url: data-uri} 或 {type:input_image,...}；
    - 尺寸用像素值（1024x1536 等），不是 2K/9:16；
    - 返回走 b64_json（部分中转会返回 url）。

    稳定性：中转站排队时单次请求可能挂 4 分钟以上，所以单次超时给到 480s，
    重试 3 次。fallback=True 时，整条通道彻底失败会自动改走 Agnes 出图，
    保证出图链路不会因为第三方中转不稳定而中断。
    """
    img = cfg.get("image") or {}
    a = cfg["agnes"]
    # ⚠ 不要在没配 endpoint 时借用 Agnes 的地址：请求格式不同
    # （这里发的是 OpenAI 风格的 input 数组，Agnes 不认），
    # 失败会被 480s 超时吞掉，看起来像"卡死"。要么配好，要么换通道。
    endpoint = (img.get("endpoint") or "").rstrip("/")
    if not endpoint:
        die("GPT Image 通道没有配 image.endpoint。\n"
            "补上（~/.workbuddy/agnes-clip.json 里加 image.endpoint / image.key），"
            "或把通道改回 Agnes（image.provider 设为 \"agnes\"）。")
    key = img.get("key") or ""
    model = img.get("model") or "gpt-image-1"

    # 尺寸换算：2K / 9:16 这类值要转成 gpt-image 认识的像素值
    def px_size():
        raw = (size or img.get("size") or "2K").strip()
        rt = (ratio or img.get("ratio") or "9:16").strip()
        if "x" in raw.lower():
            return raw
        if rt in ("9:16", "3:4"):
            return "1024x1536"
        if rt in ("16:9", "4:3"):
            return "1536x1024"
        return "1024x1024"

    payload = {
        "model": model,
        "prompt": prompt,
        "size": px_size(),
        "n": 1,
    }
    refs = [p for p in (ref_paths or []) if p]
    if refs:
        payload["input"] = [{"type": "input_image", "image_url": file_to_data_uri(p)} for p in refs]

    url = endpoint + "/images/generations"
    # 部分中转网关会用 Cloudflare 拦 python-urllib 的默认 UA，
    # 报 403 error code 1010（浏览器签名不符）。带上完整浏览器头才能出图。
    headers = {"Authorization": "Bearer " + key}
    headers.update(_browser_headers(endpoint))
    last = ""
    # 中转站有时会把带参考图的请求挂住（实测某些网关挂 300s+ 没反应）。
    # 给足排队时间，但必须有提示 —— 否则用户只看到"卡住"，不知道在等什么。
    wait = int(img.get("timeout") or 180)
    for attempt in range(3):
        try:
            if attempt > 0:
                info("第 %d 次重试（上次失败：%s）" % (attempt + 1, last[:80]))
            else:
                info("等中转站出图，最多 %ds（带参考图的中转有时会排队）…" % wait)
            d = http_json(url, payload, headers=headers, timeout=wait)
            item = (d.get("data") or [{}])[0]
            if item.get("b64_json"):
                return base64.b64decode(item["b64_json"]), {"provider": "gpt-image", "model": model}
            if item.get("url"):
                # 返回的是图床 URL，下载时同样要带浏览器头，否则图床侧也会 1010
                return http_bytes(item["url"], timeout=240,
                                  headers=_browser_headers(item["url"])), \
                    {"provider": "gpt-image", "model": model}
            last = json.dumps(d, ensure_ascii=False)[:400]
            break
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "ignore")
            last = "HTTP %s: %s" % (e.code, body[:400])
            if e.code in (400, 401, 403, 404):
                break
            time.sleep(min(20, 4 * (attempt + 1)))
        except Exception as e:
            last = str(e)
            time.sleep(min(20, 4 * (attempt + 1)))

    # 中转站挂了不要连累整条链路：自动回退到 Agnes 出图
    if fallback:
        print("[ac] [FALLBACK] GPT Image 通道失败（%s），自动回退 Agnes 出图" % last[:120],
              flush=True)
        print("[ac] [FALLBACK] 注意：agnes 画风偏写实、角色一致性弱，"
              "和 gpt-image 不是一路。回退超过 3 张就成片前必须抽查。", flush=True)
        record_channel_fallback(project_paths, "gpt-image", "agnes", last)
        mark_channel_fail("gpt-image")     # 记下来，下次先跳过它
        return agnes_image_generate(
            cfg, prompt, ref_paths=ref_paths, size=size, ratio=ratio,
            project_paths=project_paths, force_channel="agnes")
    die("GPT Image 生图失败: " + last)


def banana_image_generate(cfg, prompt, ref_paths=None, size=None, ratio=None,
                          project_paths=None, fallback=True):
    """Nano Banana 通道（Gemini 原生 generateContent 网关）。

    和另外两条通道的差别：
    - 协议是 Gemini 原生，不是 OpenAI 的 /images/generations，也不是 /chat/completions；
    - 参考图走 parts[].inlineData（base64 + mimeType），顺序就是"主人脸、场景板"；
    - 尺寸是 imageSize(1K/2K/4K) + aspectRatio，不是像素值。

    🔴 endpoint **必须自己配**（~/.workbuddy/agnes-clip.json 的 banana.endpoint）。
    这里不给默认地址：写死别人的服务器 = 别人装了 skill 会把请求和自己的 key
    发到那台机器上，既不礼貌也容易被滥用。
    """
    b = cfg.get("banana") or {}
    endpoint = (b.get("endpoint") or "").rstrip("/")
    key = b.get("key") or ""
    model = b.get("model") or "nano-banana-pro"
    image_size = (size or b.get("image_size") or "2K").strip()
    if "x" in image_size.lower():          # 误填像素值时换算回 1K/2K
        image_size = "2K" if image_size.lower().startswith("1536") else "1K"
    rt = (ratio or b.get("ratio") or "9:16").strip()
    if not key:
        if fallback:
            warn("banana 通道没有 key，回退 Agnes 出图")
            return agnes_image_generate(cfg, prompt, ref_paths=ref_paths, size=size,
                                        ratio=ratio, project_paths=project_paths,
                                        force_channel="agnes")
        die("banana 通道缺少 key（~/.workbuddy/agnes-clip.json 的 banana.key）")

    if not endpoint:
        if fallback:
            warn("banana 通道没有配 endpoint，回退 Agnes 出图")
            return agnes_image_generate(cfg, prompt, ref_paths=ref_paths, size=size,
                                        ratio=ratio, project_paths=project_paths,
                                        force_channel="agnes")
        die("banana 通道缺少 endpoint（~/.workbuddy/agnes-clip.json 的 banana.endpoint）。"
            "这个 skill 不内置任何默认网关地址，请填你自己用的那个。")

    parts = [{"text": prompt}]
    for p in (ref_paths or []):
        if not p:
            continue
        ext = os.path.splitext(p)[1].lower()
        mime = {".png": "image/png", ".webp": "image/webp"}.get(ext, "image/jpeg")
        with open(p, "rb") as f:
            parts.append({"inlineData": {"mimeType": mime,
                                         "data": base64.b64encode(f.read()).decode("ascii")}})
    payload = {
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {
            "responseModalities": ["IMAGE"],
            "imageConfig": {"imageSize": image_size, "aspectRatio": rt},
        },
    }
    url = endpoint + "/v1beta/models/%s:generateContent" % model
    headers = {"Authorization": "Bearer " + key, "Content-Type": "application/json"}
    headers.update(_browser_headers(endpoint))
    last = ""
    for attempt in range(3):
        try:
            d = http_json(url, payload, headers=headers, timeout=240)
            cands = d.get("candidates") or []
            for c in cands:
                for part in ((c.get("content") or {}).get("parts") or []):
                    inline = part.get("inlineData") or part.get("inline_data") or {}
                    if inline.get("data"):
                        return base64.b64decode(inline["data"]), \
                            {"provider": "banana", "model": model}
            last = json.dumps(d, ensure_ascii=False)[:400]
            break
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "ignore")
            last = "HTTP %s: %s" % (e.code, body[:400])
            if e.code in (400, 401, 403, 404):
                break
            time.sleep(min(20, 4 * (attempt + 1)))
        except Exception as e:
            last = str(e)
            time.sleep(min(20, 4 * (attempt + 1)))
    if fallback:
        print("[ac] [FALLBACK] banana 通道失败（%s），自动回退 Agnes 出图" % last[:160],
              flush=True)
        print("[ac] [FALLBACK] 注意：agnes 画风偏写实、角色一致性弱。"
              "回退超过 3 张就成片前必须抽查。", flush=True)
        record_channel_fallback(project_paths, "banana", "agnes", last)
        mark_channel_fail("banana")
        return agnes_image_generate(cfg, prompt, ref_paths=ref_paths, size=size,
                                    ratio=ratio, project_paths=project_paths,
                                    force_channel="agnes")
    die("banana 生图失败: " + last)


def agnes_image_generate(cfg, prompt, ref_paths=None, size=None, ratio=None,
                         project_paths=None, force_channel=None):
    """统一生图入口：按项目/全局配置走 banana / gpt-image / agnes 三条通道之一。"""
    ch = force_channel or pick_working_channel(cfg, project_paths)
    # 通道没配好就早点说清楚，别让它跑到一半静默卡死
    check_channel_ready(cfg, ch)
    try:
        raw, meta = _generate_via(cfg, ch, prompt, ref_paths, size, ratio, project_paths)
        mark_channel_ok(ch)
        return raw, meta
    except SystemExit:
        mark_channel_fail(ch)
        raise
    except Exception:
        mark_channel_fail(ch)
        raise


def _generate_via(cfg, ch, prompt, ref_paths=None, size=None, ratio=None,
                  project_paths=None):
    """按通道实际出图。"""
    if ch in ("banana", "nano-banana", "gemini"):
        return banana_image_generate(cfg, prompt, ref_paths=ref_paths, size=size,
                                     ratio=ratio, project_paths=project_paths)
    if ch in ("gpt-image", "openai"):
        return gpt_image_generate(cfg, prompt, ref_paths=ref_paths, size=size, ratio=ratio,
                                  project_paths=project_paths)
    a = cfg["agnes"]
    payload = {
        "model": a.get("image_model", "agnes-image-2.5-flash"),
        "prompt": prompt,
        "size": size or a.get("image_size", "2K"),
        "ratio": ratio or a.get("image_ratio", "9:16"),
    }
    refs = [p for p in (ref_paths or []) if p]
    if refs:
        payload["extra_body"] = {
            "image": [file_to_data_uri(p) for p in refs],
            "response_format": "b64_json",
        }
    else:
        payload["return_base64"] = True

    url = a["endpoint"].rstrip("/") + "/images/generations"
    last = ""
    # 生图实测 20-60s 出图；给 360s 一旦连接挂起就要干等 6 分钟才重试，改成 120s 快速失败快速重试。
    for attempt in range(5):
        try:
            d = http_json(url, payload, headers=agnes_headers(cfg, "image"), timeout=120)
            item = (d.get("data") or [{}])[0]
            if item.get("b64_json"):
                return base64.b64decode(item["b64_json"]), {"provider": "agnes"}
            if item.get("url"):
                return http_bytes(item["url"], timeout=120), {"provider": "agnes", "url": item["url"]}
            last = json.dumps(d, ensure_ascii=False)[:400]
            break
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "ignore")
            last = "HTTP %s: %s" % (e.code, body[:400])
            if e.code in (400, 401, 403, 404):
                break
            time.sleep(min(30, 3 * (attempt + 1)))
        except Exception as e:
            last = str(e)
            time.sleep(min(30, 3 * (attempt + 1)))
    die("Agnes 生图失败: " + last)


def frame_source(cfg, frame_path):
    """本地首帧 → 视频接口可用形式。默认 base64 data URI；配置了 frame_upload 则上传取 URL。

    ⚠️ frame_upload 是配置里的 shell 命令模板，**用 shlex 拆成参数列表执行**，
    不走 shell=True —— 避免配置被篡改后变成任意命令执行。
    """
    a = cfg["agnes"]
    up = (a.get("frame_upload") or "").strip()
    if up:
        import shlex
        try:
            parts = shlex.split(up, posix=(os.name != "nt"))
        except ValueError as e:
            die("frame_upload 命令无法解析: %s (%s)" % (up, e))
        if not parts:
            die("frame_upload 是空的")
        parts = [p.replace("{file}", frame_path) for p in parts]
        p = subprocess.run(parts, shell=False, capture_output=True, text=True,
                           timeout=300)
        out = (p.stdout or "").strip()
        url = out.splitlines()[-1].strip() if out else ""
        if not url.startswith("http"):
            die("frame_upload 没有输出公网 URL。命令: %s\nstdout: %s\nstderr: %s"
                % (" ".join(parts), out[:300], (p.stderr or "")[:300]))
        return url
    return file_to_data_uri(frame_path)


class SubmitError(Exception):
    """视频任务提交失败（队列满等），可重试。"""
    pass


class SubmitUncertain(SubmitError):
    """POST /videos 超时/连接中断 —— 服务端**可能已经建好任务并扣了费**。

    🔴 这类错误绝对不能自动重试。本集实测：第一次 1080P 出片时若干次提交
    读到 `The read operation timed out`，脚本当失败重试，服务端因此多建了
    一份任务、多扣一份钱，最后对账多出约 $11（见 2026-11-13 账单核对）。
    漏一次补一次只多花一份钱，盲重试直接翻倍。

    调用方拿到它应该：把镜头写进 clips/_uncertain.json 停下，
    人工去后台确认那个 task 是否存在，而不是再提一遍。
    """
    pass


class PaidTierNeedsConfirm(Exception):
    """免费通道都排不上，需要用付费档，但当前策略要求人工确认。

    不自动降级到付费档，是为了不烧钱。调用方捕获它之后，
    要么让用户确认（把 video.paid_requires_confirm 改 false，或本次加 --allow-paid），
    要么把这一镜留到后面再跑。
    """
    pass


def _vsz_label(a):
    """日志里显示真实分辨率档位（1080P 只在国际版可用）。"""
    v = str((a or {}).get("video_size") or "720P").strip().upper()
    return v if v in ("720P", "1080P") else "720P"


def _video_payload(cfg, model, prompt, seconds, aspect_ratio,
                   first_frame, last_frame, images, audios, seed):
    # 2026-11-12：尺寸可配。国际版 apihub.agnes-ai.com 实测接受 "1080P"，
    # 国内版只认 "720P"（写 1080P 会 400）。所以读配置，缺省仍是 720P。
    _vsz = str((cfg.get("agnes") or {}).get("video_size") or "720P").strip().upper()
    if _vsz not in ("720P", "1080P"):
        _vsz = "720P"
    payload = {"model": model, "prompt": prompt, "size": _vsz, "n": 1}
    if first_frame or last_frame:
        payload["mode"] = "keyframe"
        if first_frame:
            payload["first_frame"] = first_frame
        if last_frame:
            payload["last_frame"] = last_frame
    elif images or audios:
        payload["mode"] = "reference"
        if images:
            payload["images"] = list(images)[:5]
        if audios:
            payload["audios"] = list(audios)[:3]
    else:
        payload["mode"] = "text"
    payload["seconds"] = str(seconds)
    payload["aspect_ratio"] = aspect_ratio
    if seed is not None:
        payload["seed"] = int(seed)
    return payload


def _submit_on_tier(cfg, tier, prompt, seconds, aspect_ratio,
                    first_frame=None, last_frame=None, images=None,
                    audios=None, seed=None, quick=False, max_attempts=None):
    """在指定档位上提交一次。quick=True 时少试几轮（用于试探下一档）。
    max_attempts 显式指定时覆盖配置里的 submit_attempts（免费档省着用）。

    🔴 v2.2.0：按 tier 里 provider/模型前缀自动路由——
       provider=ark / 模型以 ep-/cgt- 开头 / 端点是 ark.cn-beijing.volces.com
       一律走 `_ark_submit`，其余照旧走 Agnes。这样 tiers 里可以混排
       火山引擎与 Agnes 通道，调度器和 _pending.json 复用同一套结构。
    """
    if _tier_is_ark(tier):
        return _ark_submit(cfg, tier, prompt, seconds, aspect_ratio,
                           first_frame, last_frame, images, audios, seed,
                           quick=quick, max_attempts=max_attempts)
    a = cfg["agnes"]
    payload = _video_payload(cfg, _tier_model(cfg, tier), prompt, seconds, aspect_ratio,
                             first_frame, last_frame, images, audios, seed)
    url = _tier_base(cfg, tier) + "/videos"
    if max_attempts is not None:
        attempts = max(1, int(max_attempts))
    else:
        attempts = 2 if quick else int(a.get("submit_attempts", 8))
    last = ""
    for i in range(attempts):
        try:
            d = http_json(url, payload, headers=_tier_headers(tier, cfg), timeout=90)
            if d.get("video_id") or d.get("id"):
                return d
            last = json.dumps(d, ensure_ascii=False)[:500]
            break
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "ignore")
            last = "HTTP %s: %s" % (e.code, body[:400])
            # 403/404 基本是这档不通（没额度/没这个模型），别死磕，直接换下一档
            if e.code in (400, 401, 403, 404):
                break
            # 队列满（503）也不值得在免费档上死磕
            if e.code == 503 and max_attempts is not None:
                break
            # 429 = 速率限制（不是队列满）。退避要长得多，否则继续撞墙。
            if e.code == 429:
                # 只试一次（分档配额模式）时别 sleep —— 立刻返回让调度器换档
                if attempts <= 1:
                    break
                wait = min(180, 30 * (2 ** i))
                info("  速率限制（HTTP 429），%ds 后重试（%d/%d）" % (wait, i + 1, attempts))
                time.sleep(wait)
                continue
            wait = min(60, 2 * (2 ** i))
            if attempts <= 1:
                break
            info("  排队中（HTTP %s），%ds 后重试（%d/%d）" % (e.code, wait, i + 1, attempts))
            time.sleep(wait)
        except Exception as e:
            last = str(e)
            low = str(e).lower()
            # 🔴 超时 = 服务端很可能已经建好任务并扣费。再 POST 一次就是双倍扣钱。
            #    宁可当作「结果未知」停下来人工核对，也不盲重试（2026-11-13 实测教训）。
            if any(k in low for k in ("timed out", "timeout", "connection reset",
                                      "eof occurred", "connection aborted",
                                      "remotedisconnected", "broken pipe")):
                raise SubmitUncertain(
                    "%s 提交结果未知（%s）——服务端可能已建任务并扣费，"
                    "请先去后台确认，不要直接重提" % (payload.get("model"), str(e)[:120]))
            wait = min(60, 2 * (2 ** i))
            info("  提交异常（%s），%ds 后重试" % (str(e)[:120], wait))
            time.sleep(wait)
    raise SubmitError(last)


# ----------------------------------------------------------------------------- ark / Seedance (火山引擎)
# 第 8 档视频通道：火山方舟 Seedance 2.5（豆包）。
# 与 Agnes 的关键差异（写代码前先看清楚，别照抄）：
#   1. 端点：POST https://ark.cn-beijing.volces.com/api/v3/contents/generations/tasks
#   2. 鉴权：Authorization: Bearer <ARK_API_KEY>；模型字段是「推理接入点 id」（ep-...），
#      不是模型名。用户提供的 2.5 = ep-20261106154430-877sp，2.0 = ep-...bvdmq，
#      mini = ep-...w2kzs，fast = ep-...5hls8。
#   3. 请求体是 content[] 多模态数组（text + image_url/video_url/audio_url），
#      与 Agnes 的 prompt/first_frame 完全不同。
#   4. 首帧必须走 role=first_frame 的 image_url，URL 支持 http(s) 或 base64 data URI。
#      🔴 Seedance 2.5 只要带首帧，ratio 必须写 "adaptive"（保持图片比例），写 9:16 会被拒。
#   5. 时长 4–30s 整数；分辨率 480p/720p/1080p；generate_audio 默认 true。
#   6. 🔴 不支持 seed 参数（2.5 明确禁了），传了直接 400 —— 复用现有 _submit_one 里的
#      seed 字段时必须先丢掉。
#   7. 轮询：GET .../contents/generations/tasks/{id}，状态 queued/running/succeeded/failed，
#      结果在 content.video_url（24 小时有效，最多 100 次下载，下载不需要鉴权）。
#   8. 🔴 并发：单账号 180 RPM / 个人 3 并发。用户明确说「这个平台是 1 并发」——
#      在 tier_slots 里写 {"<该档 idx>": 1} 就是硬约束，调度器会强制只用 1 个槽。
#   9. 🔴 24 小时 key 有效期（用户说明）—— 过期后所有档都 401，必须换 key 重跑。

def _ark_cfg_from_tier(cfg, tier):
    """把 tier 里带 provider='ark' 的字段读成一份 ark 配置；缺省值填全。
    也允许在视频通道里写顶层 ark 块作为默认（tier 里字段优先）。"""
    t = tier or {}
    top = (cfg.get("video") or {}).get("ark") or {}
    out = dict(top)
    for k in ("endpoint", "ak", "sk", "key", "model", "ratio", "resolution",
              "generate_audio", "watermark", "api_version"):
        v = t.get(k)
        if v not in (None, ""):
            out[k] = v
    out.setdefault("endpoint", "https://ark.cn-beijing.volces.com/api/v3")
    out.setdefault("api_version", "2024-08-12")
    out.setdefault("ratio", "adaptive")   # Seedance 2.5 带首帧必须 adaptive
    out.setdefault("resolution", "720p")
    out.setdefault("generate_audio", True)
    out.setdefault("watermark", False)
    return out


def _ark_headers(vc):
    key = str(vc.get("key") or vc.get("api_key") or "").strip()
    if key:
        return {"Authorization": "Bearer " + key,
                "Content-Type": "application/json"}
    ak = str(vc.get("ak") or "").strip()
    sk = str(vc.get("sk") or "").strip()
    if not (ak and sk):
        die("Ark 视频通道缺凭据：请在该档 tiers 里填 key（推荐）或 ak+sk。"
            "  24 小时 key 过期后所有档 401，换 key 重跑")
    # 用户同时提供了 AK/SK 但没填 key：给个可执行的错误信息，
    # 让 user 明白要生成 Bearer key（去方舟控制台 → API Key 管理）
    die("Ark 通道当前只支持 Bearer key。"
        " 去方舟控制台 API Key 管理新建一把，填到 tiers[i].key（或顶层 ark.key）")


def _ark_endpoint_host(cfg, tier):
    return ((tier or {}).get("endpoint") or "https://ark.cn-beijing.volces.com/api/v3").rstrip("/")


def _ark_video_payload(cfg, tier, prompt, seconds, aspect_ratio,
                       first_frame=None, last_frame=None, images=None,
                       audios=None, seed=None):
    vc = _ark_cfg_from_tier(cfg, tier)
    content = [{"type": "text", "text": prompt}]
    if first_frame:
        content.append({"type": "image_url", "image_url": {"url": first_frame},
                        "role": "first_frame"})
    if last_frame:
        content.append({"type": "image_url", "image_url": {"url": last_frame},
                        "role": "last_frame"})
    for img in (images or []):
        content.append({"type": "image_url", "image_url": {"url": img},
                        "role": "reference_image"})
    for aud in (audios or []):
        content.append({"type": "audio_url", "audio_url": {"url": aud},
                        "role": "reference_audio"})
    # 🔴 Seedance 2.5 不支持 seed；带 seed 的调用直接去掉，不要 400
    ratio = vc.get("ratio") or "adaptive"
    if first_frame or last_frame:
        ratio = "adaptive"   # 带首帧强制 adaptive，写死 9:16 会被拒
    payload = {
        "model": vc.get("model") or "ep-20261106154430-877sp",
        "content": content,
        "duration": int(max(4, min(30, int(seconds)))),
        "ratio": ratio,
        "resolution": vc.get("resolution") or "720p",
        "generate_audio": bool(vc.get("generate_audio", True)),
        "watermark": bool(vc.get("watermark", False)),
    }
    return payload


def _ark_submit(cfg, tier, prompt, seconds, aspect_ratio,
                first_frame=None, last_frame=None, images=None,
                audios=None, seed=None, quick=False, max_attempts=None):
    """Ark 提交通道。返回结构与 Agnes 保持一致：{"id"/"video_id": task_id}。"""
    a = cfg["agnes"]
    vc = _ark_cfg_from_tier(cfg, tier)
    headers = _ark_headers(vc)
    base = _ark_endpoint_host(cfg, tier)
    url = base + "/contents/generations/tasks"
    payload = _ark_video_payload(cfg, tier, prompt, seconds, aspect_ratio,
                                 first_frame, last_frame, images, audios, seed)
    if max_attempts is not None:
        attempts = max(1, int(max_attempts))
    else:
        attempts = 2 if quick else int(a.get("submit_attempts", 8))
    last = ""
    for i in range(attempts):
        try:
            d = http_json(url, payload, headers=headers, timeout=90)
            vid = d.get("id") or d.get("task_id")
            if vid:
                # 🔴 关键：把 tier 索引塞进返回，调度器 / status 都靠这个路由
                # 回 Ark 轮询，而不是 Agnes /agnesapi。
                d["_tier"] = tier.get("_idx") if tier else None
                return d
            last = json.dumps(d, ensure_ascii=False)[:500]
            break
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "ignore")
            last = "HTTP %s: %s" % (e.code, body[:400])
            if e.code in (400, 401, 403, 404):
                break
            if e.code == 429:
                if attempts <= 1:
                    break
                wait = min(180, 30 * (2 ** i))
                info("  [Ark] 限流（429），%ds 后重试（%d/%d）" % (wait, i + 1, attempts))
                time.sleep(wait)
                continue
            wait = min(60, 2 * (2 ** i))
            if attempts <= 1:
                break
            info("  [Ark] 排队中（HTTP %s），%ds 后重试（%d/%d）"
                 % (e.code, wait, i + 1, attempts))
            time.sleep(wait)
        except Exception as e:
            last = str(e)
            low = str(e).lower()
            # 与 Agnes 通道保持一致：超时 = 结果未知，服务端可能已经建任务并扣费
            if any(k in low for k in ("timed out", "timeout", "connection reset",
                                      "eof occurred", "connection aborted",
                                      "remotedisconnected", "broken pipe")):
                raise SubmitUncertain(
                    "Ark(%s) 提交结果未知（%s）——服务端可能已建任务并扣费，"
                    "请先去方舟后台确认，不要直接重提"
                    % (payload.get("model"), str(e)[:120]))
            wait = min(60, 2 * (2 ** i))
            if attempts <= 1:
                break
            info("  [Ark] 提交异常（%s），%ds 后重试（%d/%d）"
                 % (str(e)[:120], wait, i + 1, attempts))
            time.sleep(wait)
    _log_api_error("Ark-" + str((tier or {}).get("name") or "?"), last)
    raise SubmitError(last)


def ark_video_status(cfg, tier, task_id):
    """轮询 Ark 任务。tier 必须带 _idx（_ark_submit 会塞）；也允许 tier 是 int。"""
    if isinstance(tier, int):
        tier = _tier_at(cfg, tier)
    vc = _ark_cfg_from_tier(cfg, tier)
    base = _ark_endpoint_host(cfg, tier)
    url = base + "/contents/generations/tasks/" + task_id
    _old_to = socket.getdefaulttimeout()
    socket.setdefaulttimeout(30)
    try:
        try:
            d = http_json(url, headers=_ark_headers(vc), timeout=45)
        except urllib.error.HTTPError as e:
            if e.code in (404, 405):
                raise
            raise
    finally:
        socket.setdefaulttimeout(_old_to)
    # 归一化成 Agnes 的形状：status/progress/url/error
    st = str(d.get("status") or d.get("state") or "").lower()
    norm = {"queued": "queued", "running": "running",
            "succeeded": "completed", "failed": "failed",
            "cancelled": "failed"}.get(st, st or "pending")
    content = d.get("content") or {}
    out = {"status": norm, "video_id": task_id, "id": task_id}
    if norm == "completed":
        url_v = (content.get("video_url") or content.get("url")
                 or (d.get("result") or {}).get("video_url"))
        out["url"] = url_v
    if norm == "failed":
        err = (d.get("error") or {})
        out["error"] = err.get("message") or err.get("code") or json.dumps(d, ensure_ascii=False)[:400]
    if "progress" in d:
        out["progress"] = d.get("progress")
    return out


def _tier_is_ark(tier):
    if not tier:
        return False
    m = str(tier.get("model") or "").strip().lower()
    prov = str(tier.get("provider") or "").strip().lower()
    if prov in ("ark", "volcengine", "seedance", "ark-seedance"):
        return True
    # 模型字段是 ep- 开头的接入点 id 视为 Ark 档
    if m.startswith("ep-") or m.startswith("cgt-"):
        return True
    base = str(tier.get("endpoint") or "").rstrip("/").lower()
    return "ark.cn-beijing.volces.com" in base or "ark.ap-southeast.bytepluses.com" in base


def agnes_video_submit(cfg, prompt, seconds, aspect_ratio, first_frame=None,
                       last_frame=None, images=None, audios=None, seed=None,
                       force_tier=None, force_max_attempts=None):
    """按 video.tiers 的优先级提交：订阅额度 → 免费额度 → 付费。成功一档就记住它。

    省钱的两个开关（写在全局配置 video 下）：
      free_tier_max_attempts : 免费档单次提交最多试几轮（默认 1）。
                               队列满就立刻换下一档，不在免费档上死磕。
      paid_requires_confirm  : True 时付费档不会自动降级命中，
                               而是抛 PaidTierNeedsConfirm，由人工放行后才用。

    force_tier : 指定只用这一档提交（不降级）。调度器用它实现
                 「免费档 N 路 + 付费档 M 路」的分档并行配额。
    force_max_attempts : 配合 force_tier 用，限制内部重试次数。
                 分档配额模式下应传 1 —— 让这一档快速失败，
                 调度器好立刻换下一档，而不是在限流退避里把线程堵死。
    """
    tiers = video_tier_list(cfg)
    if not tiers:
        d = _submit_on_tier(cfg, None, prompt, seconds, aspect_ratio,
                            first_frame, last_frame, images, audios, seed)
        d["_tier"] = None
        return d

    vcfg = cfg.get("video") or {}
    free_max = max(1, int(vcfg.get("free_tier_max_attempts") or 1))
    paid_confirm = bool(vcfg.get("paid_requires_confirm"))
    # 付费档 = 非 flash 的那些（按量计价的模型）
    def is_paid(t):
        return not str(t.get("model") or "").endswith("-flash")

    # ---- 分档配额：只打指定那一档，不降级 ----
    if force_tier is not None:
        idx = max(0, min(int(force_tier), len(tiers) - 1))
        tier = tiers[idx]
        d = _submit_on_tier(cfg, tier, prompt, seconds, aspect_ratio,
                            first_frame, last_frame, images, audios, seed,
                            max_attempts=force_max_attempts)
        d["_tier"] = idx
        return d

    # 🔴 降级之后要定期回头试高优先级的档（ep10 事故，2026-10-28）
    #    原来一旦某档排不上就「永久降级」，之后每个镜头都从降级那档开始试，
    #    结果 ep10 的日志里 610 次全撞在企业档（503），
    #    第一档「订阅·cpk」一次都没试过 —— 用户明确要求优先用它。
    start = min(_VIDEO_TIER.get("idx", 0), len(tiers) - 1)
    _back = float(_VIDEO_TIER.get("back_after") or 0)
    if start > 0 and _back and time.time() >= _back:
        start = 0
        _VIDEO_TIER["idx"] = 0
        _VIDEO_TIER["back_after"] = 0
        info("  回到第 1 档（%s）重试" % (tiers[0]["name"] if tiers else "?"))
    errors = []
    for idx in range(start, len(tiers)):
        tier = tiers[idx]
        paid = is_paid(tier)
        if paid and paid_confirm:
            # 不自动烧钱：把免费档的失败原因留档，等人工确认
            raise PaidTierNeedsConfirm(
                "免费视频通道都排不上，需要用付费档「%s（%s）」才能继续。\n"
                "  已尝试：%s\n"
                "  确认要用付费档的话，把全局配置 ~/.workbuddy/agnes-clip.json 里\n"
                "  video.paid_requires_confirm 改成 false，或用 --allow-paid 提交本次任务。"
                % (tier["name"], tier["model"],
                   ("; ".join(errors) if errors else "无")))

        # 免费档：少试几轮，队列满就换下一档
        attempts = None
        if not paid:
            attempts = free_max
        try:
            d = _submit_on_tier(cfg, tier, prompt, seconds, aspect_ratio,
                                first_frame, last_frame, images, audios, seed,
                                max_attempts=attempts)
            if idx != _VIDEO_TIER.get("idx"):
                info("  视频通道切到第 %d 档：%s（%s）"
                     % (idx + 1, tier["name"], tier["model"]))
                _VIDEO_TIER["idx"] = idx
            d["_tier"] = idx
            return d
        except SubmitError as e:
            full = str(e)
            errors.append("%s: %s" % (tier["name"], full))
            _log_api_error(tier["name"], full)
            if idx + 1 < len(tiers):
                info("  第 %d 档 %s 排不上：%s"
                     % (idx + 1, tier["name"], full.replace("\n", " ")[:300]))
                # 降档后，之后从这一档开始试；但 5 分钟后再回头试第 1 档
                _VIDEO_TIER["idx"] = idx + 1
                _VIDEO_TIER["back_after"] = time.time() + 300
    raise SubmitError("所有视频通道都失败：\n  " + "\n  ".join(errors))


def agnes_video_status(cfg, video_id, tier_idx=None):
    tier = _tier_at(cfg, tier_idx)
    # 🔴 v2.2.0：Ark 通道走自己的轮询端点，返回归一化后的 status/url
    if _tier_is_ark(tier):
        return ark_video_status(cfg, tier, video_id)
    base = _tier_base(cfg, tier)
    host = base[:-3] if base.endswith("/v1") else base
    headers = _tier_headers(tier, cfg)
    q = urllib.parse.urlencode({"video_id": video_id, "model_name": _tier_model(cfg, tier)})
    # 🔴 socket 兜底超时（ep10 事故，2026-10-28）
    #    urllib 的 timeout 参数管不住 SSL 握手阶段：一次查询真的挂死过，
    #    整条轮询链卡了 30 分钟，S04/S07/S10 三个**已经生成完**的任务一直没被下载。
    #    加 socket 默认超时兜底，任何一步卡住都会抛异常、交给上层重试。
    _old_to = socket.getdefaulttimeout()
    socket.setdefaulttimeout(30)
    try:
        try:
            return http_json(host + "/agnesapi?" + q, headers=headers, timeout=45)
        except urllib.error.HTTPError as e:
            if e.code not in (404, 405):
                raise
        # 兜底：部分入口只有 OpenAI Videos 兼容的 /v1/videos/{id}
        return http_json(base + "/videos/" + video_id, headers=headers, timeout=45)
    finally:
        socket.setdefaulttimeout(_old_to)


# ----------------------------------------------------------------------------- music (optional, comfy)

def comfy_auth_headers(mus_cfg):
    """ComfyUI 的 Basic Auth 头。music.auth 形如 "user:pass"，为空则不带头。"""
    raw = (mus_cfg.get("auth") or "").strip()
    if not raw:
        return {}
    import base64 as _b64
    return {"Authorization": "Basic " + _b64.b64encode(raw.encode("utf-8")).decode()}


def comfy_submit(mus_cfg, workflow, client_id="agnes-clip"):
    endpoint = mus_cfg["endpoint"].rstrip("/")
    d = http_json(endpoint + "/prompt", {"prompt": workflow, "client_id": client_id},
                  headers=comfy_auth_headers(mus_cfg), timeout=120)
    if "prompt_id" not in d:
        die("ComfyUI 提交失败: " + json.dumps(d, ensure_ascii=False)[:600])
    return d["prompt_id"]


def comfy_wait(mus_cfg, prompt_id, timeout=1800):
    endpoint = mus_cfg["endpoint"].rstrip("/")
    t0 = time.time()
    while time.time() - t0 < timeout:
        time.sleep(15)
        try:
            h = http_json(endpoint + "/history/" + prompt_id,
                          headers=comfy_auth_headers(mus_cfg), timeout=60)
        except Exception:
            continue
        if prompt_id not in h:
            info("  配乐生成中 %ds" % int(time.time() - t0))
            continue
        st = h[prompt_id].get("status", {})
        if st.get("status_str") == "error":
            die("配乐生成失败")
        outs = []
        for _nid, o in h[prompt_id].get("outputs", {}).items():
            for key in ("audio", "gifs", "videos"):
                outs.extend(o.get(key, []))
        return outs
    die("配乐等待超时")


def build_music_workflow(mus_cfg, caption, duration, seed, lyrics=None):
    return {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": mus_cfg["unet"], "weight_dtype": "default"}},
        "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": mus_cfg["clip"], "type": "minimax", "device": "default"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": mus_cfg["vae"]}},
        "4": {"class_type": "MiniMaxMusic3TextEncode", "inputs": {
            "clip": ["2", 0], "caption": caption,
            "lyrics": lyrics if lyrics else "[Instrumental]",
            "seed": seed, "max_duration": float(duration),
            "cfg_scale": mus_cfg.get("cfg", 1.8), "top_k": mus_cfg.get("top_k", 50)}},
        "5": {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["4", 0]}},
        "6": {"class_type": "EmptyMiniMaxMusic3LatentAudio", "inputs": {"seconds": float(duration), "batch_size": 1}},
        "7": {"class_type": "KSampler", "inputs": {
            "model": ["1", 0], "seed": seed, "steps": mus_cfg.get("steps", 28), "cfg": mus_cfg.get("cfg", 1.8),
            "sampler_name": "euler", "scheduler": "simple",
            "positive": ["4", 0], "negative": ["5", 0], "latent_image": ["6", 0], "denoise": 1.0}},
        "8": {"class_type": "VAEDecodeAudio", "inputs": {"samples": ["7", 0], "vae": ["3", 0]}},
        "9": {"class_type": "SaveAudioMP3", "inputs": {"audio": ["8", 0], "filename_prefix": "ac_bgm_%d" % seed, "quality": "V0"}},
    }


def do_music_comfy(cfg, paths, duration=None, caption=None, seed=None, lyrics=None, force=False):
    m = cfg.get("music") or {}
    if not m.get("endpoint"):
        die("未配置配乐 ComfyUI 端点（music.endpoint）。不需要配乐可跳过，assemble 会输出无配乐版")
    duration = duration or m.get("duration", 100)
    caption = caption or m.get("caption")
    seed = seed or int(time.time()) % 100000
    lyrics = lyrics if lyrics is not None else m.get("lyrics")
    dst = os.path.join(paths["audio"], "bgm.mp3")
    # 幂等：同一 seed 的配乐已存在就跳过，除非 --force
    if os.path.exists(dst) and not force:
        meta_p = os.path.join(paths["audio"], "bgm.meta.json")
        if os.path.exists(meta_p):
            try:
                meta = json.load(open(meta_p, encoding="utf-8"))
                if meta.get("seed") == seed and meta.get("duration") == float(duration):
                    info("配乐已存在（seed=%s），跳过。--force 可重生成" % seed)
                    return
            except Exception:
                pass
    info("生成配乐 %.1f 秒 ..." % duration)
    pid = comfy_submit(m, build_music_workflow(m, caption, duration, seed, lyrics))
    outs = comfy_wait(m, pid)
    if not outs:
        die("配乐没有输出")
    item = outs[0]
    q = urllib.parse.urlencode({"filename": item.get("filename"),
                                "subfolder": item.get("subfolder", ""),
                                "type": item.get("type", "output")})
    raw = http_bytes(m["endpoint"].rstrip("/") + "/view?" + q,
                     headers=comfy_auth_headers(m))
    with open(dst, "wb") as f:
        f.write(raw)
    try:
        json.dump({"seed": seed, "duration": float(duration), "caption": caption,
                   "lyrics": lyrics or "[Instrumental]", "provider": "comfyui"},
                  open(os.path.join(paths["audio"], "bgm.meta.json"), "w", encoding="utf-8"),
                  ensure_ascii=False, indent=2)
    except Exception:
        pass
    info("配乐 -> audio/bgm.mp3 (%.1f MB)" % (len(raw) / 1e6))


# ----------------------------------------------------------------------------- music · 火山引擎
# 火山引擎「AI 音乐生成」（豆包音乐模型）OpenAPI。
# 签名为火山自有 V4：中间密钥是【二进制】，不是十六进制（官方文档示例可直接反推验证）。
# 两个入口不互通：GenBGMForTime = 按时长后付费，GenBGM = 套餐包。走错报 200028。

VOLC_ERR_HINT = {
    "200028": "没有可用资源包 / 未开通「按时长计费」。去 AI 音乐生成控制台把后付费开关打开，"
              "或确认调的是 GenBGMForTime 而不是套餐包的 GenBGM",
    "50000001": "版权相似度校验没通过。把 Text 写具体（乐器/情绪/场景/节奏），或开 music.volc.rewrite",
    "InvalidAccessKey": "AccessKey 不存在，核对 AK",
    "SignatureDoesNotMatch": "签名不匹配，通常是 SK 填错或本机时间偏差超过 5 分钟",
}


def _volc_cfg(cfg):
    m = cfg.get("music") or {}
    vc = dict(DEFAULT_MUSIC["volc"])
    vc.update({k: v for k, v in (m.get("volc") or {}).items() if v not in (None, "")})
    return vc


def _volc_sign(vc, payload, action, api_version):
    """返回 (要发的 headers, query string)。Host 只参与签名，不放发送头里由 urllib 自己补。"""
    ak = (vc.get("ak") or "").strip()
    sk = (vc.get("sk") or "").strip()
    if not ak or not sk:
        die("火山配乐缺 AK/SK。跑 `ac.py setup` 或配置界面「配乐」TAB 填 AccessKey / SecretKey")
    region = vc.get("region") or "cn-beijing"
    service = vc.get("service") or "imagination"
    host = vc.get("host") or "open.volcengineapi.com"
    t = time.gmtime()
    xdate = time.strftime("%Y%m%dT%H%M%SZ", t)
    short = xdate[:8]
    query = "Action=%s&Version=%s" % (urllib.parse.quote(action, safe=""),
                                      urllib.parse.quote(api_version, safe=""))
    payload_hash = hashlib.sha256(payload).hexdigest()
    signed_headers = "content-type;host;x-content-sha256;x-date"
    canonical = "\n".join([
        "POST", "/", query,
        "content-type:application/json",
        "host:" + host,
        "x-content-sha256:" + payload_hash,
        "x-date:" + xdate,
        "", signed_headers, payload_hash,
    ])
    scope = "%s/%s/%s/request" % (short, region, service)
    sts = "\n".join(["HMAC-SHA256", xdate, scope,
                     hashlib.sha256(canonical.encode("utf-8")).hexdigest()])

    def _h(key, msg):
        return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()

    k = _h(sk.encode("utf-8"), short)
    k = _h(k, region)
    k = _h(k, service)
    k = _h(k, "request")
    sig = hmac.new(k, sts.encode("utf-8"), hashlib.sha256).hexdigest()
    headers = {
        "Content-Type": "application/json",
        "X-Date": xdate,
        "X-Content-Sha256": payload_hash,
        "Authorization": "HMAC-SHA256 Credential=%s/%s, SignedHeaders=%s, Signature=%s"
                         % (ak, scope, signed_headers, sig),
    }
    return headers, query


def volc_request(vc, action, body, timeout=90):
    host = vc.get("host") or "open.volcengineapi.com"
    api_version = vc.get("api_version") or "2024-08-12"
    payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
    headers, query = _volc_sign(vc, payload, action, api_version)
    url = "https://%s/?%s" % (host, query)
    req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "ignore"))
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "ignore")
        try:
            return json.loads(raw)
        except Exception:
            die("火山接口 HTTP %s: %s" % (e.code, raw[:400]))
    except Exception as e:
        die("火山接口连不上（%s）：%s" % (host, e))


def _volc_error(d):
    err = ((d or {}).get("ResponseMetadata") or {}).get("Error") or {}
    code = str(err.get("Code") or "").strip()
    if not code:
        return None
    msg = err.get("Message") or ""
    hint = VOLC_ERR_HINT.get(code)
    for k, v in VOLC_ERR_HINT.items():
        if k.lower() in code.lower():
            hint = v
            break
    return "%s %s%s" % (code, msg, ("\n  → " + hint) if hint else "")


def _volc_prompt(caption, idx, total):
    """分段时给模型一点接续提示，否则每段都像重新开头。"""
    base = (caption or "").strip()
    if total <= 1:
        return base
    if idx == 1:
        tail = "这是同一首曲子的第 1 段（共 %d 段），安静铺陈，结尾不要收死，留给下一段接上" % total
    elif idx == total:
        tail = "这是同一首曲子的最后一段（第 %d/%d 段），承接上一段的乐器与调性，情绪收拢，自然收尾" % (idx, total)
    else:
        tail = ("这是同一首曲子的第 %d/%d 段，保持和上一段相同的乐器编制、调性与速度，"
                "小幅递进，不要出现明显的重新起段" % (idx, total))
    return (base + "。" if base else "") + tail + "。纯器乐，无人声。"


def volc_music_chunk(vc, text, seconds):
    body = {"Text": text, "Duration": int(round(seconds)),
            "Version": vc.get("model_version") or "v5.0"}
    if vc.get("rewrite"):
        body["EnableInputRewrite"] = True
    action = vc.get("action") or "GenBGMForTime"
    d = volc_request(vc, action, body)
    e = _volc_error(d)
    if e:
        die("火山配乐提交失败：\n  " + e)
    res = d.get("Result") or {}
    tid = res.get("TaskID") or res.get("TaskId") or (d.get("TaskID") or "")
    if not tid:
        die("火山配乐没返回 TaskID：" + json.dumps(d, ensure_ascii=False)[:400])
    info("  任务 %s 已提交（%d 秒），轮询中 ..." % (str(tid)[:18], int(round(seconds))))
    t0 = time.time()
    interval = float(vc.get("poll_interval") or 8)
    limit = float(vc.get("timeout") or 900)
    while time.time() - t0 < limit:
        time.sleep(interval)
        q = volc_request(vc, "QuerySong", {"TaskID": tid})
        qe = _volc_error(q)
        if qe:
            die("火山配乐查询失败：\n  " + qe)
        r = q.get("Result") or {}
        st = r.get("Status")
        if st == 2:
            detail = r.get("SongDetail") or {}
            url = detail.get("AudioUrl") or ""
            if not url:
                die("火山配乐成功但没给 AudioUrl")
            return url, detail.get("Duration")
        if st == 3:
            fr = r.get("FailureReason") or {}
            msg = "%s %s" % (fr.get("Code"), fr.get("Msg") or "")
            hint = VOLC_ERR_HINT.get(str(fr.get("Code")), "")
            die("火山配乐生成失败：%s%s" % (msg, ("\n  → " + hint) if hint else ""))
        info("  生成中 %ds（状态 %s）" % (int(time.time() - t0), st))
    die("火山配乐等待超时（%ds）" % int(limit))


def _audio_to_wav(cfg, src, dst):
    exe = have_ffmpeg(cfg)
    if not exe:
        die("拼接配乐需要 ffmpeg，但没找到")
    ff_run(exe, ["-y", "-loglevel", "error", "-i", src, "-vn",
                 "-ar", "44100", "-ac", "2", dst])
    return dst


def _stitch_bgm(cfg, parts, out_mp3, target, fade=2.0):
    """多段交叉淡化拼成一条，再做响度归一化 —— 归一化必须在拼接之后。"""
    exe = have_ffmpeg(cfg)
    if not exe:
        die("拼接配乐需要 ffmpeg，但没找到")
    os.makedirs(os.path.dirname(os.path.abspath(out_mp3)), exist_ok=True)
    tmp = out_mp3 + ".stitch.wav"
    if len(parts) == 1:
        ff_run(exe, ["-y", "-loglevel", "error", "-i", parts[0], "-t", "%.2f" % target,
                     "-ar", "44100", "-ac", "2", tmp])
    else:
        args = []
        for p in parts:
            args += ["-i", p]
        chain = []
        prev = "[0:a]"
        for i in range(1, len(parts)):
            lab = "[x%d]" % i
            chain.append("%s[%d:a]acrossfade=d=%.2f:c1=tri:c2=tri%s" % (prev, i, fade, lab))
            prev = lab
        args += ["-filter_complex", ";".join(chain), "-map", prev,
                 "-t", "%.2f" % target, "-ar", "44100", "-ac", "2", tmp]
        ff_run(exe, ["-y", "-loglevel", "error"] + args)
    ff_run(exe, ["-y", "-loglevel", "error", "-i", tmp,
                 "-af", "loudnorm=I=-23:TP=-2:LRA=7",
                 "-c:a", "libmp3lame", "-b:a", "192k", out_mp3])
    try:
        os.remove(tmp)
    except Exception:
        pass
    return out_mp3


def do_music_volc(cfg, paths, duration=None, caption=None):
    vc = _volc_cfg(cfg)
    m = cfg.get("music") or {}
    duration = float(duration or m.get("duration", 100))
    caption = caption or m.get("caption")
    chunk_max = float(vc.get("chunk_max") or 60)
    fade = 2.0
    # 纯音乐单次官方上限 60 秒；超长就切成 n 段，每段留出交叉淡化的重叠
    n, each = 1, duration
    for cand in range(1, 13):
        per = (duration + fade * (cand - 1)) / cand
        if per <= chunk_max + 1e-6:
            n, each = cand, per
            break
    else:
        die("配乐时长 %.0f 秒太长，分段也算不下（上限 %d 段）" % (duration, 12))
    info("火山引擎配乐：%.0f 秒，分 %d 段（每段 %.0f 秒，交叉淡化 %.0f 秒）"
         % (duration, n, each, fade))
    tmpdir = os.path.join(paths["audio"], "_volc")
    os.makedirs(tmpdir, exist_ok=True)
    parts = []
    for i in range(1, n + 1):
        text = _volc_prompt(caption, i, n)
        url, real = volc_music_chunk(vc, text, each)
        raw_path = os.path.join(tmpdir, "part%d.raw" % i)
        download_file(url, raw_path, timeout=300)
        with open(raw_path, "rb") as f:
            head = f.read(4)
        # 服务端实际返 WAV（Content-Type 常被标成 video/mp4，别信）
        wav = os.path.join(tmpdir, "part%d.wav" % i)
        if head == b"RIFF":
            os.replace(raw_path, wav)
        else:
            _audio_to_wav(cfg, raw_path, wav)
        parts.append(wav)
        info("  第 %d/%d 段就绪%s" % (i, n, ("（服务端时长 %.1fs）" % real) if real else ""))
    dst = os.path.join(paths["audio"], "bgm.mp3")
    _stitch_bgm(cfg, parts, dst, duration, fade)
    size = os.path.getsize(dst) / 1e6
    info("配乐 -> audio/bgm.mp3 (%.1f MB，火山引擎)" % size)


def do_music(cfg, paths, duration=None, caption=None, seed=None, provider=None,
             lyrics=None, force=False):
    prov = (provider or (cfg.get("music") or {}).get("provider") or "comfyui").strip().lower()
    if prov in ("volc", "volcengine", "doubao", "ark"):
        return do_music_volc(cfg, paths, duration, caption)
    if prov in ("comfyui", "comfy", "local", ""):
        return do_music_comfy(cfg, paths, duration, caption, seed, lyrics, force)
    die("不认识的配乐通道 %r，可选 comfyui / volc" % prov)


def cmd_music(args):
    cfg, paths = load_project(args.dir)
    do_music(cfg, paths, args.duration, args.caption, args.seed,
             provider=getattr(args, "provider", None),
             lyrics=getattr(args, "lyrics", None),
             force=getattr(args, "force", False))


# ----------------------------------------------------------------------------- init

def init_project(root, title=None, force=False):
    for d in PROJECT_DIRS:
        os.makedirs(os.path.join(root, d), exist_ok=True)

    cfg_path = os.path.join(root, "project.json")
    if os.path.exists(cfg_path) and not force:
        info("project.json 已存在，跳过（--force 覆盖）")
    else:
        # 项目文件只存创作参数；并发/轮询/超时等运行参数一律走全局配置，避免项目里写死后无法调优
        cfg = {
            "title": title or os.path.basename(root.rstrip("/\\")),
            "created": time.strftime("%Y-%m-%d %H:%M:%S"),
            "ffmpeg": "ffmpeg",
            "agnes": {
                "seconds": DEFAULT_AGNES["seconds"],
                "aspect_ratio": DEFAULT_AGNES["aspect_ratio"],
                "image_size": DEFAULT_AGNES["image_size"],
                "image_ratio": DEFAULT_AGNES["image_ratio"],
            },
        }
        save_json(cfg_path, cfg)
        info("已创建 project.json（凭据与并发参数在 ~/.workbuddy/agnes-clip.json）")

    shots_path = os.path.join(root, "script", "shots.json")
    if not os.path.exists(shots_path):
        save_json(shots_path, {"shots": []})
        info("已创建 script/shots.json")

    readme = os.path.join(root, "README.md")
    if not os.path.exists(readme):
        with open(readme, "w", encoding="utf-8") as f:
            f.write("# %s\n\n由 agnes-clip-平哥分享版 管理。\n\n"
                    "| 目录 | 内容 |\n|---|---|\n"
                    "| script/ | story.md 剧本、shots.json 镜头表 |\n"
                    "| assets/characters/ | 角色定妆图 / 人脸参考 |\n"
                    "| assets/props/ | 道具参考 |\n"
                    "| frames/ | 每镜首帧图 |\n"
                    "| clips/ | 每镜视频片段 |\n"
                    "| audio/ | 配乐 |\n"
                    "| out/ | 成片 final.mp4 |\n" % (title or os.path.basename(root)))
    info("项目已就绪: " + root)


def cmd_init(args):
    init_project(os.path.abspath(args.dir), args.title, args.force)


# ----------------------------------------------------------------------------- story

STORY_SYSTEM = """你是资深竖屏短剧编剧兼分镜师。你的任务不是写解说词，而是写一场能拍的戏：
有场景、有动作、有微表情、有对白、有口型。

零、先立骨架（没有骨架不许写分镜）
0.1 logline 必须四要素齐全：谁 + 想要什么 + 遇到什么阻碍 + 最后变成什么。只写"她穿越了十个朝代"不算。
0.2 母题 `motif`：一个具体物件或动作贯穿全片，首镜出现、末镜回应（开头空手，结尾手里多了它）。
0.3 每镜必须给 `intensity`（-5~+5 的情绪值）、`purpose`（推进/停顿/转折）、`because`（因为上一镜____，所以这一镜____）、`audience`（观众该想什么）。
    全片要有至少一个最低点和一个最高点，禁止连续三镜同一 intensity。
0.4 禁止连续两镜都是"站着看/望着远处"。每镜必须有一个具体动作（推门、抬手、跨过、抓起、放下）。
0.5 写完做删一镜测试：删掉一镜故事不残缺，那镜就是废镜，重写。
0.6 **逻辑链必须闭合**（用户明确要求，剧本阶段就要判断逻辑全不全）：
    每一镜都要能回答「观众凭什么知道下一镜会发生」。
    · 上一镜必须提供动机/触发/线索，本镜的动作必须是**回应**上一镜，台词必须**回答**上一镜的疑问。
    · 凡是引入新元素（新角色、第三方播报、关键道具）的镜，后面**必须至少有一镜明确反应它**，否则这个元素是白给的。
    · 凡是「转折/高潮」的镜，前两镜内必须已经出现让观众能想到这个转折的线索。
    · 台词里出现的每个信息，观众要么之前见过，要么这一镜就是刻意的「揭晓」且有铺垫。
0.7 **结尾必须是动作高潮，不能平淡收场**：
    最后一镜必须落在一个**具体的肢体动作**上（拥抱/挨打/揪耳朵/扛东西/挥手回头/泼水/鞠躬…），
    不能是「两人站着说完最后一句」。最后一镜的 `intensity` 要接近全片最高。
    选一个模式并写进 `ending_mode` 字段（可选：hug / slap / ear_pinch / carry_log / sweep /
    spit_take / wave_back / light_up / bow_apology / phone_pickup）。
0.8 **问答必须闭环：谁问了，下一镜必须有人答**：
    · 只要某一镜的台词是**问句**（以「？/?」结尾，或句尾带「吗/呢」，或结尾三字内有「谁/哪儿/哪里/为何/多少」），
      那么提问的人**必须出现在下一镜的同框人物里**，而且下一镜的台词要真在应答他。
    · 最常见的破绽是：A 问了一句，下一镜 A 直接退场，只剩 B 在讲别的事——这句问就白问了，
      观众会一直等着听答案，整段像剪断了。
      （实测事故：羊大爷问「小伙子，你跟谁住一块啊？」，猫哥一句没答就切到下一镜，对话悬空。）
    · 修法：补一镜回答，并且尽量让回答**顺带埋伏笔**（例：猫哥答「就我一个，媳妇儿在家守店呢。」，
      这句正好解释了后面猫嫂为什么守着空锅发火）。
    · 唯一例外：电视播报 / 广播 / 电话那头在回应（说话人是 anchor / vo 之类），不算悬空。

0.85 **问句和答句必须是同一个问题**（ep05 实测，用户反馈「情节不顺畅」）：
    · 「猫嫂问『这折耳根一斤卖几个钱？』→ 猫哥答『您尝尝值不值这个价』」——
      问的是**价格**，答的是**好不好吃**，被问的老汉全程没答那句问，观众会一直等着听答案。
    · 写完把每一对「问句 → 下一镜台词」并排读一遍：
      **答句必须正面覆盖问句的话题**。问价格就要答价格（哪怕只答一个数字），
      问好不好吃就答好不好吃。实在要转话题，得让台词里**先答一句再转**。
    · 常见的合法修法：把问句和答句合并成同一句里先答后转，
      例：「三毛一斤，您尝尝，值不值这个价。」——「三毛一斤」答了价格，后面才转话题。
0.86 **冲突方不能天降**（ep05 实测，用户反馈「情节不顺畅」）：
    · 反派/找茬的人**第一次出现**时，前面必须已经交代过他的存在或他的来由。
      否则观众第一个问题是「他刚才在哪、怎么现在才发现」。
    · 合法铺垫（任选其一，**越具体越好**）：
      ① 画面线索：坡边的**旧界碑**、围栏、标牌、石柱、木牌 —— 让主角经过时**没当回事**，
         观众看到了、记住了，后面他从这个方向出现就顺理成章；
      ② 台词线索：路过的人提过「这块地有人管」「那户姓X的脾气不好」；
      ③ 主角自己说漏：「这是谁家的地来着？」——没人接，于是埋下祸根。
    · 写成画面时，线索要**真的画出来**（写进 frame.prompt），
      光在 because 字段里写不算——观众看不见。
0.87 **人跑了就别再莫名回来**（ep05 实测，用户反馈「情节不顺畅」）：
    · 如果某一镜写了「一窝蜂跑掉/落荒而逃」，下一镜又「聚回来吃饭」，
      中间**必须交代折返**，否则观众懵「跑了怎么又回来了」。
    · 三种合法写法：
      ① 干脆**删掉离场镜**（最省事）；
      ② 把离场改成**喜剧性的小插曲**，下一镜明确写「被请回来/追回来/拉回来」；
      ③ 离场本身就是剧情的一部分（比如去搬东西、去救人），下一镜交代去向。
    · 写完检查：离场镜之后的两镜内，有没有出现「回来」的动作或台词？
      没有就是硬伤。
0.88 **每一镜都要能被删掉测试**（ep05 实测，用户反馈「情节不顺畅」）：
    · 随机删掉任意一镜，如果故事照样成立 → 这镜是废镜，重写或合并。
    · 特别检查**过场镜**（「一行人赶到河边」「大家开始收拾」这类）——
      它们最容易被写成风景介绍，删了故事反而更顺。
    · 群戏里每一个出场角色都要有**存在理由**：
      谁是来帮忙的？谁只是凑热闹的？谁有名词/有动作？
      纯凑人数的角色要么给他一句台词，要么让他别出现。

0.9 **美食号专用规则（题材是做饭/出菜时才用，非美食题材跳过）**：
    详见 references/food_show.md。核心五条：
    · **3 秒钩子**：第 1 镜就要出现「麻烦/挑战」，不许铺垫日常。
    · **炒菜段零台词**：炒菜的镜头（切菜/颠勺/装盘）**不写台词**，
      把台词省下来给前后冲突。那30 多秒就是让观众「看饿了」的地方，塞进对话观众会分心。
      把台词留空写成 ""。
    · **手活要拆成单独镜头**：备菜 / 切菜 / 扔刀 / 热锅下料 / 翻锅 / 收汁装盘，
      每样单独一镜（5-9 秒），机位要换（切菜用案板特写、颠勺用灶台中景、装盘用传菜口特写）。
    · **不许吵架**：反派挑衅后，主角的回应是**把菜端上让对方尝**，不是回嘴。
      手艺人靠手艺赢，一动手就 low 了。反派认输的信号写「耳朵耷拉+ 肩膀垮了 + 把盘子推回去」。
    · **结尾只有两种收法**：① 征服顾客（端盘→对方动筷→对方低头认输）；
      ② 被老婆/搭档当众夸（把围裙披上、手掌按胸口、说「我老公这手艺，够吃一辈子」）。
      不要「两人并肩看夕阳」这种淡收场。末镜 intensity = +5，台词 ≤ 12 字。
    · 🔴 **因果链两条铁律**（用户两次指出过，写反例时对照检查）：
      ① **反派必须先踩手艺，主角接战才有理由。**
         只压价不踩手艺 → 主角那句「我跟你干」是凭空来的，观众会问「做给谁看？」
         ✓ 狼兄：「一块五，爱卖不卖。你那豆角子，配叫镇店菜？」
           猫哥：「就配。这半筐豆角，我照样炒一盘。」
      ② **反派上门必须有来由，不能天降。**
         「他没尝过就来说菜一般」是硬伤。
         ✓ 主角在菜市场当众承诺过 → 狼兄是来**验收承诺**的，进门先闻到香味
      · 顺手把**道具的来路交代清楚**（例：把「菜被截了」改成「就剩这半筐」），
        一举解决接战的赌注 + 前面客人为什么走，比事后解释省力得多。

一、戏怎么写
0. 先定基调：用户要温暖/治愈/积极，结尾必须落在重逢、和解、希望或日常的暖上；不要用死亡、绝症、苦情收尾。冲突可以有，但要给出出口。
1. 先定一场戏的时间、地点、天气、光源，再写人物。场景要能被镜头拍出来，不要写心理活动。
1.5 每个分镜必须写全四项：`scene`（含 `id` / 时间 / 地点 / 天气 / 光源）、`char`（人物）、`speaker`（谁说话）、`line`（对白）。
    全片只设 1–3 个场景，每个场景一个 `scene.id`。同一场景的镜头必须复用同一个 id；小场景对话只换机位和景别，不换布景，避免画面乱跳。
1.6 每个场景必须写“场景圣经” `scene.set`：5–8 条具体陈设，写到材质和颜色（例：“白瓷砖墙”“不锈钢煮面大锅冒热气”“红底塑料菜单牌”“木方桌配红色塑料凳”“玻璃门饮料冷柜”）。这是同一场景所有镜头共用的布景，禁止每镜另想一套。
1.7 每个场景必须写 `scene.axis`：谁在画左、谁在画右，三个机位都在轴线同一侧，整场不许换边。
    每个分镜的 frame.prompt 必须写清"景别 + 机位关系 + 人物在画面哪一侧"，例如
    "over-the-shoulder from behind him: she is framed on the left third, his shoulder soft in the right foreground"。
    缺了"哪一侧"模型就会自由发挥，一发挥就跳轴。
1.7.1 每个场景必须给机位表 `scene.angles`：键是机位名（wide / counter / table / door，或自定义），值是英文机位描述（摄影机在哪、朝哪、什么景别）。每个分镜用 `angle` 字段引用其中一个机位。同一场景的镜头只换机位，不换布景。
1.8 每个分镜写 `cast`：这一镜画面里出现的**所有**人物（角色 name 组成的数组）。画面里只能有这些人，绝不能出现背景路人、其他食客。
1.85 frame.prompt 必须写清这一镜台词提到的实物和位置：几碗面、碗放在谁面前、谁坐在哪个位置、手里拿的什么。台词说“两碗”就必须是两碗，说“对面”就必须能看到对面那个位置。只写“medium shot, warm light”会让画面和台词对不上。
1.9 每个角色必须有 `outfit_en`：全片固定不变的一套服装（上衣/下装/鞋/配件），写到颜色和材质。所有镜头复用同一套，禁止中途换衣服。
1.95 中国文化锚：写中式场景就写到底，不要写成日式。面馆要写白瓷砖墙、不锈钢大锅、红底菜单、塑料凳、玻璃饮料柜；不要写吧台、暖帘、居酒屋、榻榻米、寿司台。
2. 每一镜只做 1 个主要动作；一个连续长镜头，禁止切镜，video_prompt 禁止出现 cut to / jump cut。
3. 景别跨度不超过 2 倍（中远景 ↔ 腰部以上中景），禁止直接怼脸特写。
4. 同框不超过 2 人。同框时 frame.prompt 必须写明第二个角色的发型、服装颜色与材质、站位与朝向（参考图只锁主角的脸）。
5. 不写五官长相（脸由参考图锁定）；不写"史诗、震撼、杰作"；不写颜色光带。
5.5 角色一律是东亚人（中国人）长相。desc_en 必须以 "East Asian Chinese" 开头；每条 video_prompt 里要写明 All characters are East Asian Chinese with East Asian facial features, black hair, dark eyes。名字用英文时尤其要强调，否则模型会把人做成欧美人。
5.6 中餐餐具细节：筷子平放在碗沿或筷架上，不要直立插在饭/面里（像上香，是禁忌）。frame.prompt 里写清 chopsticks resting on the bowl rim。

二、微表情（必须写成过程）
不要写"她笑了/她难过"。写肌肉的顺序和眼神的变化，例如：
- "嘴角先轻轻提了一下，笑意才慢慢漫到眼底"
- "视线先落下，下唇收紧，再缓缓松开"
每镜最多 2 个微表情，只在腰以上景别使用。

三、对白与口型（这是片子的主体）
6. 至少一半镜头要有角色真正说出口的台词，第一镜就有人开口，最后一镜用一句台词收尾。不要通篇旁白。
7. 台词写进 line，说话人写进 speaker（角色 name；画外旁白写 "VO"）。每镜只说一句，≤18 个汉字，口语化、有潜台词，不要念说明书。
7.1 **短句不许单独成镜**：8 个字以内（「陈屿。」「我知道。」「嗯。」）不要占一个镜头——Agnes 一镜最少 4 秒，短句单独成镜必然空 2 秒。这种回应直接并在**相邻那一镜**里，当第二个人接话（管线也会自动合并）。
7.2 单镜时长硬约束：`seconds` 只能是 "4"–"12" 的字符串。台词镜按"字数/4.2 + 1 秒"给，封顶 8 秒；无台词镜按动作给。
8. 有台词的镜头必须用 waist-up medium shot 或 medium close-up，保证嘴部清楚可见；不要用远景说台词。
9. video_prompt 里必须原样引用台词，并写清口型同步，固定写法：
   The character speaks in Mandarin Chinese with precise lip-sync: "台词" —
   mouth shapes each syllable clearly, jaw and lips move naturally;
   keep the face turned toward the listener or camera so the mouth stays visible.
   台词前后各留 0.5 秒不说话，让口型和动作有呼吸感。

四、镜头语言（要灵活，不要十条一个样）
10. 全片景别要有变化：建立镜头用 wide / medium-wide，对话用 waist-up 或 medium close-up，情绪点可以用 close-up，但相邻镜头景别跨度不超过 2 倍。
11. 每镜 2–3 段运镜，写法要换：推近、拉远、跟随、环绕/环视（slow arc / orbit）、升降、手持、定点。同一种运镜不要连续用超过两镜。
11.5 全片用 1–2 次环视镜头（camera slowly arcs around the subject），用在情绪落点或三人同框，不要用在台词特写。
11.6 同一场景里紧接的两镜，如果是同一机位、同一组人在说话（正反打、接话），把后一镜标成 `"link": "prev"`：
     管线会直接取上一镜的**最后一帧**当这一镜的首帧，场景、站位、碗的位置全部接上，不会跳。
     注意：link=prev 的镜头不要再靠文生图首帧，也不要跨场景使用；接力镜头的 frame.prompt 仍要写画面内容，但只需要描述“从上一帧继续发生什么”。
12. 每镜写清 shot_size 和 camera 两个字段，video_prompt 用带时间码的 beat 落实。
13. 不要每镜都写 7 秒。时长由台词字数、beat 数、景别自动计算，你只需让内容配得上长度：宽景多给环境，特写少给动作。
14. **AI 画面里不能出现任何文字**。每镜 video_prompt 末尾必须加：
    No on-screen text, no subtitles, no captions, no watermark — clean image only.
    （字幕只在最后 ffmpeg 合成阶段按真实人声生成，不能烘进 AI 画面。）

只输出 JSON，不要 markdown 代码块，不要任何解释。格式：
{
  "title": "片名",
  "logline": "一句话故事",
  "genre": "类型",
  "characters": [
    {"name": "girl", "desc": "中文：年龄/性别/发型/体型/基础服装/气质",
     "desc_en": "East Asian Chinese, 24-year-old woman, shoulder-length black hair, slim",
     "outfit_en": "cream knit cardigan over a dark navy dress, black flat shoes",
     "voice": "zh-CN-XiaoxiaoNeural"}
  ],
  "props": [{"name": "prop_1", "desc": "中文", "desc_en": "English"}],
  "shots": [
    {
      "id": "S01",
      "duration": 0,
      "scene": {
        "id": "shop", "slug": "老街面馆·夜",
        "time": "深夜", "place": "老街面馆内", "weather": "无风，夜静", "light": "暖黄吊灯 + 窗外路面泛蓝光",
        "set": ["白瓷砖墙", "不锈钢煮面大锅冒热气", "红底塑料菜单牌", "木方桌配红色塑料凳", "玻璃门饮料冷柜", "墙上挂钟"],
        "angles": {
          "wide": "wide view from just inside the entrance looking toward the counter",
          "counter": "camera behind the counter looking across it at the dining tables",
          "table": "camera across the window-side table facing the window seat"
        }
      },
      "angle": "wide",
      "link": "",
      "char": "girl",
      "cast": ["girl"],
      "shot_size": "wide / medium-wide / waist-up medium / medium close-up",
      "camera": "dolly in slowly / follow / arc / static ...",
      "action": "中文：这一镜唯一的主要动作",
      "micro": "中文：微表情过程",
      "intensity": -5,
      "purpose": "推进",
      "because": "因为上一镜____，所以这一镜____",
      "audience": "观众此刻该想什么",
      "ending_mode": "",
      "speaker": "girl",
      "line": "角色真正说出口的中文台词（≤18字）",
      "frame": {"mode": "swap", "prompt": "English first-frame prompt: location, outfit, lighting, composition, camera distance. Do NOT describe facial features. End with: Keep the face, identity and hairstyle exactly as in the reference image."},
      "video_prompt": "English: one continuous shot, no cuts. 0-3s ... 3-6s ... 6-8s ... Include the Mandarin line verbatim with precise lip-sync and a micro-expression process. Audio: ambience."
    }
  ]
}

要求：
- characters 1–2 个；props 0–3 个。
- duration 可以留 0，管线会按台词字数、beat 数、景别自动计算（4–12 秒）。
- 景别和运镜要有变化，不要十条一个样；对话镜头必须是腰以上。
- 8 镜的片子至少 4 镜有台词；6 镜至少 3 镜；不要把所有台词堆在最后。
- 第一镜建立场景并开口，最后一镜用台词收尾。
- 每个镜头必须填 `intensity`（-5~+5）、`purpose`（推进/停顿/转折/高潮）、`because`、`audience`；
  最后一镜必须填 `ending_mode`（结尾动作高潮的模式名）。
- 结尾镜不能只是站着说话，必须有明确肢体动作。"""


def generate_story(cfg, paths, idea, n_shots, seconds, title=None):
    require_agnes_creds(cfg)
    total = int(n_shots * float(seconds))
    user = ("创意：%s\n镜头数：%d\n每镜时长：约 %s 秒（总时长约 %d 秒）\n%s"
            % (idea, n_shots, seconds, total,
               ("片名：%s" % title) if title else "片名你自己起。"))
    content = agnes_text(cfg, [
        {"role": "system", "content": STORY_SYSTEM},
        {"role": "user", "content": user},
    ], temperature=0.8, timeout=300, max_tokens=16000)

    data = parse_json_block(content)
    if not isinstance(data, dict) or "shots" not in data:
        content2 = agnes_text(cfg, [
            {"role": "system", "content": "把下面的内容修复成合法 JSON，只输出 JSON，不要解释：\n" + content[:30000]},
            {"role": "user", "content": "只输出 JSON"},
        ], temperature=0.2, timeout=300, max_tokens=16000)
        data = parse_json_block(content2)
        if not isinstance(data, dict) or "shots" not in data:
            die("剧本模型没有返回合法 JSON。原始输出前 800 字：\n" + content[:800])
    return normalize_story(data, n_shots, seconds, title, cfg, paths)


def parse_json_block(text):
    t = (text or "").strip()
    t = re.sub(r"^```(?:json)?\s*", "", t)
    t = re.sub(r"\s*```$", "", t)
    try:
        return json.loads(t)
    except Exception:
        pass
    m = re.search(r"\{[\s\S]*\}", t)
    if m:
        try:
            return json.loads(m.group(0))
        except Exception:
            return None
    return None


FEMALE_VOICES = ["zh-CN-XiaoxiaoNeural", "zh-CN-XiaoyiNeural", "zh-CN-liaoning-XiaobeiNeural"]
MALE_VOICES = ["zh-CN-YunxiNeural", "zh-CN-YunjianNeural", "zh-CN-YunyangNeural"]


def _gender_hint(text):
    t = (text or "").lower()
    if any(k in t for k in ("\u5973", "female", "woman", "girl", "\u5979")):
        return "f"
    if any(k in t for k in ("\u7537", "male", "man", "boy", "\u4ed6")):
        return "m"
    return "f"


def assign_voices(chars):
    """同一部片子里不同角色尽量给不同音色，并纠正性别不匹配的音色。"""
    used = set()
    for c in chars:
        hint = _gender_hint((c.get("desc") or "") + " " + (c.get("desc_en") or ""))
        pool = FEMALE_VOICES if hint == "f" else MALE_VOICES
        other = MALE_VOICES if hint == "f" else FEMALE_VOICES
        v = (c.get("voice") or "").strip()
        # 模型给错的性别音色直接丢弃
        if v and v not in other and v not in used:
            used.add(v)
            c["voice"] = v
            continue
        pick = next((x for x in pool if x not in used), None)
        if not pick:
            pick = pool[0]
        used.add(pick)
        c["voice"] = pick
    return chars


CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def count_beats(vp):
    """数视频提示词里有几个带时间码的镜头 beat（0-3s / 3-6s …）。"""
    hits = re.findall(r"\d+(?:\.\d+)?\s*(?:-|–|—)\s*\d+(?:\.\d+)?\s*s", vp or "")
    return max(1, len(hits))


def calc_duration(line, beats, shot_size=""):
    """按台词字数、镜头 beat 数、景别自动算这条镜头该多长（4–12 秒）。

    中文语速约 4.2 字/秒；景别越大，需要的时间越多（看得清空间）；
    特写可以短，宽景要长。模型给的 duration 只作参考，最终以这里为准。
    """
    n = len(CJK_RE.findall(line or ""))
    speech = (n / 4.2 + 1.2) if n else 0.0
    size = (shot_size or "").lower()
    if "medium-wide" in size or "medium wide" in size:
        space = 1.6
    elif "wide" in size:
        space = 2.2
    elif "close" in size:
        space = 0.6
    else:
        space = 1.2
    action = beats * 1.7 + space
    if n:
        # 有台词：以台词为锚。一句 13 字约 3.1 秒说话，加 1 秒起落就是 4-5 秒，
        # 不再让"动作/空间"把镜头撑到 7-10 秒（那会变成前 6 秒干站着）。
        d = speech + 0.9
        if "wide" in size:
            d += 0.5
        return max(4, min(8, int(round(d))))
    return max(4, min(12, int(round(action))))


def _clean_cn(t):
    t = (t or "").strip()
    for p in ("中文：", "中文:", "Chinese:", "中文描述："):
        if t.startswith(p):
            t = t[len(p):].strip()
    return t


def _scene_id_from_place(place):
    p = (place or "scene").strip()
    for suf in ("靠窗桌", "柜台", "门口", "店内", "内景", "外景", "桌边", "窗边"):
        p = p.replace(suf, "")
    p = re.sub(r"[^\w\-]+", "_", p).strip("_")
    return p or "scene"


def _merge_scene_ids(ids):
    """把“面馆靠窗桌/面馆柜台/面馆门口”这类同一地点的 id 合并成一个。"""
    uniq = sorted(set(ids), key=len)
    mapping = {}
    for x in uniq:
        base = x
        for y in uniq:
            if y != x and len(y) >= 2 and y in x:
                base = y
                break
        mapping[x] = base
    return [mapping[x] for x in ids]


def normalize_story(data, n_shots, seconds, title=None, cfg=None, paths=None):
    """把模型返回的剧本补齐成规范镜头表。

    🔴 2026-11-12 补 cfg / paths 两个参数：函数里要用
    `character_type_clause(cfg, paths)` 给每个镜的 video_prompt 加角色外观约束，
    但这两个值一直没传进来 → 一跑到那儿就 NameError 崩。
    （老版本一路带着这个雷，因为 story 生成要走云端 key，很少真跑。）
    """
    chars = data.get("characters") or []
    if not isinstance(chars, list) or not chars:
        chars = [{"name": "hero", "desc": "主角", "desc_en": "the main character"}]
    char_names = []
    for c in chars:
        name = (c.get("name") or "hero").strip()
        c["name"] = name
        c["desc"] = _clean_cn(c.get("desc"))
        if not c.get("desc_en"):
            c["desc_en"] = c.get("desc") or name
        de = (c.get("desc_en") or "").strip()
        if "east asian" not in de.lower() and "chinese" not in de.lower():
            de = "East Asian Chinese, " + de
        c["desc_en"] = de
        c["outfit_en"] = (c.get("outfit_en") or "").strip()
        char_names.append(name)
    assign_voices(chars)

    props = data.get("props") or []
    if not isinstance(props, list):
        props = []
    for p in props:
        p["name"] = (p.get("name") or "prop").strip()
        if not p.get("desc_en"):
            p["desc_en"] = p.get("desc") or p["name"]

    shots = data.get("shots") or []
    if not isinstance(shots, list) or not shots:
        die("剧本没有镜头")
    raw_ids = []
    for s in shots[:n_shots]:
        sc = s.get("scene")
        if isinstance(sc, dict):
            sid_ = (sc.get("id") or "").strip() or _scene_id_from_place(sc.get("place") or sc.get("slug"))
        else:
            sid_ = _scene_id_from_place(str(sc or ""))
        raw_ids.append(sid_)
    scene_ids = _merge_scene_ids(raw_ids)
    out = []
    for i, s in enumerate(shots[:n_shots]):
        sid = "S%02d" % (i + 1)
        dur = 7  # 占位；下面按台词/beat/景别重算
        ch = s.get("char") or char_names[0]
        if ch not in char_names:
            ch = char_names[0]
        frame = s.get("frame") or {}
        mode = frame.get("mode") if frame.get("mode") in ("source", "swap") else "swap"
        fp = (frame.get("prompt") or "").strip()
        if mode == "swap" and not fp:
            fp = ("Cinematic film still of the character in a scene matching the story, medium shot, "
                  "natural lighting, shallow depth of field. "
                  "Keep the face, identity and hairstyle exactly as in the reference image.")
        vp = (s.get("video_prompt") or "").strip()
        if not vp:
            vp = ("One continuous shot, no cuts. The character moves naturally in the scene, "
                  "the camera slowly pushes in, natural light, cinematic realism.")
        line = (s.get("line") or "").strip()
        if len(line) > 18:
            line = line[:18]
        speaker = (s.get("speaker") or "").strip()
        if line:
            if not speaker:
                speaker = ch
            elif speaker != "VO" and speaker not in char_names:
                speaker = ch
        else:
            speaker = ""
        scene = s.get("scene") or {}
        if isinstance(scene, str):
            scene = {"slug": scene}
        if not isinstance(scene, dict):
            scene = {}
        scene["id"] = scene_ids[i]
        # 场景圣经：陈设清单 + 机位表（同一场景的所有镜头必须共用同一份）
        st = scene.get("set")
        if isinstance(st, str):
            st = [st]
        scene["set"] = [x.strip() for x in (st or []) if isinstance(x, str) and x.strip()]
        if not isinstance(scene.get("angles"), dict):
            scene["angles"] = {}
        angle = (s.get("angle") or "").strip() or "wide"
        angle = re.sub(r"\s+", "-", angle)[:40]
        scene["angles"].setdefault(angle, "")
        # 本镜 cast 白名单：只能出现这些人，不许有背景路人
        cast = s.get("cast")
        if isinstance(cast, str):
            cast = [cast]
        cast = [c for c in (cast or []) if c in char_names]
        if cast and ch not in cast:
            ch = cast[0]
        if not cast:
            cast = [ch]
        cast = list(dict.fromkeys(cast))
        action = _clean_cn(s.get("action"))
        micro = _clean_cn(s.get("micro"))
        shot_size = (s.get("shot_size") or "").strip()
        camera = (s.get("camera") or "").strip()
        # 时长由内容决定：台词字数 + 时间码 beat 数 + 景别
        if not line and s.get("duration"):
            try:
                dur = max(4, min(12, int(round(float(s["duration"])))))
            except Exception:
                dur = calc_duration(line, count_beats(vp), shot_size)
        else:
            dur = calc_duration(line, count_beats(vp), shot_size)
        # 台词必须落在镜头前段：写死开口窗口，禁止拖到最后
        if line:
            n_cjk = len(CJK_RE.findall(line))
            spoken = max(1.2, n_cjk / 4.2)
            lead = 0.5 if dur <= 6 else 0.7
            speak_end = min(dur - 0.6, lead + spoken)
            if speak_end <= lead + 0.6:
                speak_end = max(lead + 0.8, dur - 1.0)
            timed = (' Timing: the character starts speaking at about %.1fs and finishes the line by %.1fs; '
                     'after %.1fs only a silent reaction — never delay the line to the end of the shot.'
                     % (lead, speak_end, speak_end))
            # 口型指令：默认普通话；镜头规格里写了 dialect 就换成对应方言，
            # 让画面里的人自己就在说那种话，口型和叠上去的方言 TTS 对得上。
            dialect = (s.get("dialect") or "").strip()
            if dialect:
                lang = ("%s with precise lip-sync" % dialect)
                extra = ("the accent is clearly audible in the mouth shapes, "
                         "the tongue and jaw follow the local pronunciation, not standard Mandarin")
            else:
                lang = "Mandarin Chinese with precise lip-sync"
                extra = "mouth shapes each syllable clearly, jaw and lips move naturally"
            # 🔴 口型朝向：多人对话镜必须让角色**看着对方**，不能一律朝镜头。
            #    实测 ep03 踩过：原来这里硬写 "keep the face turned toward the camera"，
            #    结果所有对话镜的人物都把脸转向观众——S02 猫哥站在大爷旁边抬着爪要帮忙，
            #    脸却看着镜头；S07 两人对话时都低头看盘子不互相看。
            #    现在按同框人数分两种说法：
            #      · 两人及以上 → 转向对话对象、眼神落在对方脸上，头微侧四分之三朝镜头（嘴看得见）
            #      · 独角戏  → 朝向镜头（本来就没有对方可看）
            scene_cast = [c for c in (s.get("cast") or [ch]) if c]
            if len(scene_cast) >= 2:
                facing = ("the face is turned toward the other character in the scene, "
                          "eyes locked on the listener's face, the head angled three-quarters toward "
                          "the lens so the mouth stays visible")
            else:
                facing = ("the face is turned toward the camera so the mouth stays visible, "
                          "the eyes looking past the lens")
            lips = (' The character speaks in %s: "%s" — '
                    '%s; %s.'
                    % (lang, line, extra, facing))
            low = vp.lower()
            if "precise lip-sync" not in low and "lip sync" not in low:
                vp = vp.rstrip() + timed + lips
            else:
                vp = vp.rstrip() + timed
        if "no subtitles" not in vp.lower() and "no on-screen text" not in vp.lower():
            vp = vp.rstrip() + " No on-screen text, no subtitles, no captions, no watermark — clean image only."
        if "east asian" not in vp.lower() and "anthropomorphic animal" not in vp.lower():
            vp = vp.rstrip() + character_type_clause(cfg, paths)
        out.append({
            "id": sid,
            "duration": dur,
            "scene": scene,
            "angle": angle,
            "cast": cast,
            "link": (s.get("link") or "").strip().lower(),
            "intensity": s.get("intensity"),
            "purpose": (s.get("purpose") or "").strip(),
            "because": (s.get("because") or "").strip(),
            "audience": (s.get("audience") or "").strip(),
            "char": ch,
            "shot_size": shot_size,
            "camera": camera,
            # ---- 逻辑字段（剧本阶段自检用，见 references/logic_check.md）----
            "intensity": s.get("intensity"),
            "purpose": (s.get("purpose") or "").strip(),
            "because": (s.get("because") or "").strip(),
            "audience": (s.get("audience") or "").strip(),
            "ending_mode": (s.get("ending_mode") or "").strip(),
            "action": action,
            "micro": micro,
            "speaker": speaker,
            "frame": {"mode": mode, "prompt": fp},
            "video_prompt": vp,
            "line": line,
        })

    # 同一场景统一布景与机位表：取第一条非空的，避免每个镜头各长一套
    byscene = {}
    for s in out:
        k = s["scene"]["id"]
        cur = byscene.setdefault(k, {"set": [], "angles": {}})
        if not cur["set"] and s["scene"].get("set"):
            cur["set"] = list(s["scene"]["set"])
        for a, d in (s["scene"].get("angles") or {}).items():
            if d and not cur["angles"].get(a):
                cur["angles"][a] = d
            cur["angles"].setdefault(a, d)
    for s in out:
        k = s["scene"]["id"]
        # 🔴 兜底走 scene_set_for：面馆场景给面馆清单，其它场景留空。
        #    （原来直接 list(DEFAULT_SCENE_SET)，面馆也拿到空清单）
        s["scene"]["set"] = byscene[k]["set"] or list(
            scene_set_for(s["scene"].get("place"), k))
        angles = byscene[k]["angles"] or {}
        for a in {s.get("angle") or "wide"}:
            if not angles.get(a):
                angles[a] = DEFAULT_ANGLES.get(a, a.replace("-", " "))
        s["scene"]["angles"] = angles

    out = merge_short_shots(out)

    return {
        "title": title or data.get("title") or "untitled",
        "logline": data.get("logline") or "",
        "genre": data.get("genre") or "",
        "characters": chars,
        "props": props,
        "shots": out,
    }


def merge_short_shots(shots, max_chars=6):
    """短台词不单独成镜：并进相邻镜，避免 Agnes 4 秒下限里空掉两秒。

    合并条件（缺一条就单独成镜）：
    1. ≤6 个汉字的短回应（「陈屿。」「我知道。」「嗯。」）；
    2. 与上一镜同场景，且上一镜还没并过别的句子；
    3. 合并后画面不超过 2 人；如果接话的人本来不在画面里，把他补进 cast 变成双人镜头；
    4. 两句合起来能装进 8 秒。
    """
    out = []
    for s in shots:
        line = (s.get("line") or "").strip()
        n = len(CJK_RE.findall(line))
        if out and 0 < n <= max_chars:
            prev = out[-1]
            speaker = s.get("speaker") or s.get("char")
            cast = list(prev.get("cast") or [])
            if (prev["scene"]["id"] == s["scene"]["id"] and not prev.get("extra_lines")
                    and (speaker in cast or len(cast) < 2)):
                if speaker not in cast:
                    cast.append(speaker)
                    prev["cast"] = cast
                    fp = (prev.get("frame") or {}).get("prompt") or ""
                    prev.setdefault("frame", {})["prompt"] = (
                        fp.rstrip() + " Frame this as a TWO-SHOT: %s is also in frame, "
                        "facing the other person, both faces visible." % speaker)
                total_chars = len(CJK_RE.findall(prev.get("line") or "")) + n
                need = total_chars / 4.2 + 1.9
                if need <= 8:
                    prev["extra_lines"] = [{"speaker": speaker, "line": line}]
                    prev["duration"] = max(prev["duration"], min(8, int(round(need + 0.4))))
                    prev["video_prompt"] = (prev["video_prompt"].rstrip() +
                        ' Then %s answers briefly, a different voice: "%s" — short reply, '
                        'natural lip movement, the camera stays on both of them.'
                        % (speaker, line))
                    info("%s 的「%s」只有 %d 字，并入 %s（该镜 %ss，双人）"
                         % (s["id"], line, n, prev["id"], prev["duration"]))
                    continue
        out.append(s)
    for i, s in enumerate(out):
        s["id"] = "S%02d" % (i + 1)
    return out


def write_story_files(paths, story):
    title = story["title"]
    lines = ["# " + title, ""]
    if story.get("logline"):
        lines += ["> " + story["logline"], ""]
    if story.get("genre"):
        lines += ["类型：" + story["genre"], ""]

    lines += ["## 角色", ""]
    for c in story["characters"]:
        voice = ("（音色 %s）" % c["voice"]) if c.get("voice") else ""
        lines.append("- **%s**%s：%s" % (c["name"], voice, c.get("desc", "")))
    if story.get("props"):
        lines += ["", "## 道具", ""]
        for p in story["props"]:
            lines.append("- **%s**：%s" % (p["name"], p.get("desc", "")))

    # 场景分组：同场景镜头共用一张场景板
    groups = {}
    for s in story["shots"]:
        groups.setdefault(scene_key(s), []).append(s)
    lines += ["", "## 场景分组", "", "| 场景 | 地点 | 光线 | 镜号 |", "|---|---|---|---|"]
    for k, g in groups.items():
        sc = g[0].get("scene") or {}
        lines.append("| %s | %s | %s | %s |" % (
            k, sc.get("place") or "-", sc.get("light") or "-",
            ", ".join(x["id"] for x in g)))

    lines += ["", "## 分镜表", "", "| 镜号 | 时长 | 场景 | 说话人 | 台词 |", "|---|---|---|---|---|"]
    for s in story["shots"]:
        slug = (s.get("scene") or {}).get("slug") or "-"
        who = s.get("speaker") or "-"
        if who == "VO":
            who = "旁白"
        lines.append("| %s | %ss | %s | %s | %s |" % (
            s["id"], s["duration"], slug, who, s.get("line") or ""))

    lines += ["", "## 剧本正文", ""]
    for s in story["shots"]:
        sc = s.get("scene") or {}
        slug = sc.get("slug") or "未命名场景"
        lines.append("### %s · %s · %ss" % (s["id"], slug, s["duration"]))
        meta = " / ".join([x for x in (sc.get("time"), sc.get("place"), sc.get("weather"), sc.get("light")) if x])
        if meta:
            lines.append("- **场景**：" + meta)
        _link = (s.get("link") or "").strip().lower()
        if _link == LINK_REF_WORD:
            lines.append("- **接力**：多图接力 —— 上一镜尾帧 + 角色脸 + 场景板重新生成本镜首帧")
        elif _link in ("prev", "tail", "prev-tail", "prev_tail"):
            lines.append("- **接力**：首帧取上一镜尾帧（场景/站位直接接上）")
        lines.append("- **机位**：" + (s.get("angle") or "wide"))
        if s.get("intensity") is not None:
            lines.append("- **情绪**：%s（%s）" % (s.get("intensity"), s.get("purpose") or ""))
        if s.get("because"):
            lines.append("- **因果**：" + s["because"])
        if s.get("audience"):
            lines.append("- **观众该想**：" + s["audience"])
        shot = " / ".join([x for x in (s.get("shot_size"), s.get("camera")) if x])
        if shot:
            lines.append("- **镜头**：" + shot)
        who = s.get("speaker")
        who_txt = "旁白" if who == "VO" else (who or "无台词")
        lines.append("- **人物**：%s；说话：%s" % (s.get("char") or "-", who_txt))
        if s.get("action"):
            lines.append("- **动作**：" + s["action"])
        if s.get("micro"):
            lines.append("- **微表情**：" + s["micro"])
        if s.get("line"):
            who = "旁白" if s.get("speaker") == "VO" else s.get("speaker")
            lines.append("- **对白**：%s：「%s」" % (who, s["line"]))
        else:
            lines.append("- **对白**：（无台词）")
        lines.append("")

    lines += ["> 镜头表机器可读版本见 `script/shots.json`。", ""]

    os.makedirs(os.path.dirname(paths["story"]), exist_ok=True)
    with open(paths["story"], "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    save_json(paths["shots"], story)


def text_provider(cfg):
    return ((cfg.get("text") or {}).get("provider") or "workbuddy").lower()


def do_story(cfg, paths, idea, n_shots, seconds, title=None):
    # 推理用 WorkBuddy 默认时，不调外部 API：把提示词落盘，交给当前会话模型写 shots.json
    if text_provider(cfg) == "workbuddy":
        total = int(n_shots * float(seconds))
        # 🔴 编剧流程固定化（ep05 用户反馈「每次都不一样」）：
        #    以前只丢一段提示词就让人写分镜，等于**跳过骨架直接写分镜**，
        #    质量全看当场发挥。现在落盘的是一份**完整的编剧作业单**：
        #    先填工单 → 定三张表 → 逐镜填四空 → 结构硬伤自查 → 才写 shots.json。
        prompt = (STORY_SYSTEM + "\n\n---\n\n创意：%s\n镜头数：%d\n每镜时长：约 %s 秒（总时长约 %d 秒）\n%s\n"
                  % (idea, n_shots, seconds, total,
                     ("片名：%s" % title) if title else "片名你自己起。"))
        prompt += (
            "\n---\n\n"
            "## 你必须按这个顺序作业（不许跳步）\n\n"
            "### 作业单 Step 1：先写这六行（写完存到 script/story_brief.md）\n\n"
            "```\n"
            "我想让观众感觉到：\n"
            "主角想要：\n"
            "他的阻碍：\n"
            "最后他变成了：\n"
            "必须出现的画面：（最多 3 个）\n"
            "绝对不能出现的：\n"
            "```\n\n"
            "### 作业单 Step 2：三张表（写完存到 script/story_brief.md）\n\n"
            "1. **情绪曲线表**：每镜一个 -5~+5 的值，先排完再写镜头。\n"
            "   要有最低点（60%-75% 处）和最高点（最后 1-2 镜），禁止连续三镜同值。\n"
            "2. **母题**：一个具体物件/动作贯穿全片，首镜出现、末镜回应。\n"
            "3. **出场表**：每个角色的功能定位、首次出场镜、必有名词/动作。\n"
            "   填不出「必有名词/动作」的角色就别让他出场。\n\n"
            "### 作业单 Step 3：逐镜填这四个空（填不出「因为上一镜…」= 废镜，删掉）\n\n"
            "1. 这一镜的作用（推进/停顿/转折）\n"
            "2. 因为上一镜 ______，所以这一镜 ______\n"
            "3. 他在这里做什么（必须是一个动作，不能是「站着看」）\n"
            "4. 观众看完应该想 ______\n\n"
            "### 作业单 Step 4：结构硬伤自查（写完逐条对照，错了就改）\n\n"
            "- **问句和答句是同一个问题吗？**（问价格不能答好不好吃）\n"
            "- **冲突方天降了吗？**（前面要有界碑/标牌/台词线索，画面线索要写进 frame.prompt）\n"
            "- **人跑了又莫名回来了吗？**（离场后两镜内要交代「请回来」）\n"
            "- **每一镜删掉测试**：删了故事照样成立的就是废镜\n\n"
            "### 作业单 Step 5：才写 shots.json\n\n"
            "写完把 shots.json 写到 script/shots.json，然后**必须**跑：\n\n"
            "```\n"
            "python <skill>/scripts/ac.py check <项目目录>\n"
            "```\n\n"
            "有「必须改」就回去改，**不许带着问题往下跑视频**。\n\n"
            "完整方法论见 references/screenwriting_playbook.md。\n")
        p = os.path.join(paths["root"], "script", "story_prompt.md")
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            f.write(prompt)
        die("推理当前设为 WorkBuddy 默认：剧本应由当前会话模型按 script/story_prompt.md 直接写入 "
            "script/shots.json（无需外部 key）。写好后再运行 auto。")
    info("生成剧本与镜头表（%d 镜，按内容自动算时长）..." % n_shots)
    story = generate_story(cfg, paths, idea, n_shots, seconds, title)
    write_story_files(paths, story)
    info("剧本 -> script/story.md，镜头表 -> script/shots.json（%d 镜）" % len(story["shots"]))
    return story


def cmd_story(args):
    cfg, paths = load_project(args.dir)
    do_story(cfg, paths, args.idea, args.shots, args.seconds, args.title)


# ----------------------------------------------------------------------------- characters

def _is_animal_character(desc):
    """这个角色是不是拟人动物（猫/羊/狗…）。

    🔴 坑（实测 ep03 羊大爷）：角色卡和三视图的提示词里原本**硬写**
       "East Asian Chinese person"，羊大爷的设定卡于是有 4/9 格画成了人脸，
       只有正面全身是羊。定妆图本身是对的，卡却错了 —— 同一镜里两种物种。
       所以凡是 desc 里出现拟人动物特征，都必须把"人"的措辞换成"动物"。
    """
    d = (desc or "").lower()
    for w in ("anthropomorphic", "anthropomorphic animal", "cat ", "kitten", "dog ", "puppy",
              "sheep", "ram", "fox", "rabbit", "bear", "panda", "lion", "tiger", "wolf",
              "otter", "raccoon", "squirrel", "mouse", "goat", "deer", "horse", "pig ",
              "cow ", "chicken", "duck", "monkey", "elephant", "hippo", "turtle", "frog",
              "whale", "dolphin", "penguin", "owl", "eagle", "parrot", "snake", "lizard",
              # 🔴 漏词修复（实测 ep05）：词表里没有具体犬种，
              #    「an elderly female poodle dog」被判成人类 →
              #    于是加了真人定性句（human face / no fur / human hands），
              #    把贵宾犬画成了人脸。
              #    凡是「犬种名 + dog」都要算动物。
              "poodle", "spaniel", "terrier", "retriever", "husky", "corgi",
              "dachshund", "chihuahua", "pug", "mastiff", "collie", "shepherd",
              "samoyed", "dalmatian", "bulldog", "doberman", "boxer", "beagle",
              "corgi", "akita", "shiba", "malamute", "rottweiler", "greyhound",
              # 其它容易漏的具体物种
              "chinchilla", "hamster", "ferret", "hedgehog", "parrot", "macaw",
              "cockatoo", "toucan", "flamingo", "pelican", "heron", "stork",
              "hedgehog", "capybara", "lemur", "sloth", "meerkat", "mongoose",
              "antelope", "gazelle", "bison", "buffalo", "llama", "alpaca",
              "camel", "donkey", "mule", "koala", "wombat", "kangaroo",
              "raccoon", "badger", "weasel", "otter", "seal", "walrus"):
        if w in d:
            return True
    return False


def _is_human_character(desc):
    """这个角色是不是**人类**（不是拟人动物）。

    🔴 坑（实测 ep04 卖菜阿姨）：世界观锚里写着
       "every inhabitant is an anthropomorphic animal"，模型会把画面里**所有人**
       都画成兽脸——包括明确写了 "an elderly Tujia woman" 的角色。
       修法：desc 里明确说「是人类」时，提示词要显式声明
       "a real human being, human skin, no fur, human face, not an animal muzzle"，
       把「人类」和「动物」这两组词从概念上分开。
    """
    d = (desc or "").lower()
    # 先排除动物（描述里出现动物词就不是人类）
    if _is_animal_character(desc):
        return False
    # 🔴 强人类标记优先（实测 ep05）：
    #    「a real human being」是**明确声明**，比任何泛称都可靠。
    #    有它就一定是人，哪怕描述里混进了别的词。
    for w in ("a real human", "real human being", "human being",
              "human skin", "human face", "human hands"):
        if w in d:
            return True
    # 🔴 泛称要防一手：狗也可能是「an elderly female poodle」，
    #    拟人动物的描述里也常有「female cat」「young man」这类词。
    #    所以泛称只在**没有出现明显动物特征词**时才认。
    if any(w in d for w in ("fur", "muzzle", "paws", "whiskers", "tail",
                            "ears", "coat", "pelt", "fluffy", "curly coat")):
        # 出现动物体征，但也要看有没有明确的人类声明（上面已处理），没有就判动物
        return False
    for w in ("elderly woman", "elderly man", "middle-aged woman",
              "middle-aged man", "young woman", "young man",
              "old woman", "old man", "woman", "man",
              "grandmother", "grandfather", "aunt", "uncle",
              "farmer", "peasant", "worker", "shopkeeper", "driver"):
        if w in d:
            return True
    return False


def _species_clause(desc, who="East Asian Chinese person"):
    """按物种返回提示词片段：动物角色不能出现"人脸/黑发/东亚人"这些词。"""
    if _is_animal_character(desc):
        return ("an anthropomorphic animal character with a full furry animal head, "
                "a furry muzzle and snout, animal ears and a tail, "
                "standing upright on two legs and wearing everyday clothes. "
                "The face is the animal's own face — no human skin, no human face, "
                "no human nose, no human lips, no human eyebrows. "
                "Fur covers the head, muzzle, arms, legs and paws. "
                "The same animal species with the identical fur colouring, markings, "
                "horns or ears in every panel.")
    if _is_human_character(desc):
        # 🔴 人类角色：必须显式说「是人」，否则世界观锚的 anthropomorphic animal 会把她变成兽脸
        return ("a real human being — a human person with a human face, human skin with no fur "
                "anywhere on the body, human eyes, human nose and human lips, "
                "human hands with human fingers and human skin, natural human skin texture and "
                "pores, real human wrinkles and age lines, human hair. "
                "This character is a human being, NOT an animal and NOT an anthropomorphic "
                "animal character: no fur, no muzzle, no animal ears, no tail, no paws. "
                "This is a real person living among anthropomorphic animal neighbours.")
    return who + ". East Asian facial features, black hair, dark eyes, natural East Asian skin tones."


def make_turnaround(cfg, paths, name):
    """生成角色三视图（正面 / 侧面 / 背面），用于形象确认与扩展。"""
    exe = have_ffmpeg(cfg)
    cdir = char_dir(paths, name)
    src = os.path.join(cdir, "face_ref.jpg")
    if not os.path.exists(src):
        die("找不到 %s 的 face_ref.jpg" % name)
    meta = load_json(os.path.join(cdir, "meta.json"), {})
    species = _species_clause(meta.get("desc") or "")
    prompt = ("Character turnaround sheet of %s: the same character shown in "
              "three full-body views side by side — front view, side view, back view. "
              "%s "
              "Identical face, fur or hairstyle, body proportions and outfit "
              "across all three views. Pure white background, even flat lighting, full body in frame, "
              "orthographic, like a game character design sheet. No text, no watermark." % (species, species))
    info("%s 生成三视图 ..." % name)
    raw, _ = agnes_image_generate(cfg, prompt, ref_paths=[src], project_paths=paths)
    save_image_bytes(raw, os.path.join(cdir, "turnaround.jpg"), exe)
    info("%s 三视图 -> assets/characters/%s/turnaround.jpg" % (name, name))


# --------------------------------------------------------------------------- 角度分格裁切
#
# 设定卡里本来就有正面/侧面/背面，但首帧生成一直只喂 face_ref.jpg（正面），
# 于是拍侧背面时模型只能自己脑补 → 转个角度脸就漂。
# 这里把设定卡按白色分隔带自动定位格子，裁成独立小图存进 assets/characters/<名>/views/，
# 首帧按机位挑对应角度喂进去。
#
# 为什么不写死比例：Agnes 和 GPT Image 两个通道出的卡尺寸不同（1254 vs 2048），
# 分格位置也不完全一致。实测用"白底列投影找分隔带"两边都稳。

VIEW_NAMES = ("front", "side", "back")


def _card_panels(img_path):
    """在设定卡上半部找竖直白色分隔带，返回各格的 x 区间。

    只用 Pillow，不依赖 numpy——大多数环境没装，装依赖会让 skill 跑不起来。
    算法：逐列统计「该列在中上部有多少比例的像素接近纯白」，连续超阈值的列
    合成一条分隔带，再把贴边的（画布边界）去掉，剩下的中点即为格线。
    """
    from PIL import Image
    im = Image.open(img_path).convert("L")     # 灰度：白 = 255
    w, h = im.size                              # 原图尺寸
    y0, y1 = int(h * 0.04), int(h * 0.56)
    crop = im.crop((0, y0, w, y1))
    cw, ch = crop.size                          # 裁片尺寸（只有高度变了）
    px = crop.load()
    # 每列的「近白行数」占比
    ratio = []
    for x in range(cw):
        n = 0
        for y in range(ch):
            if px[x, y] > 232:
                n += 1
        ratio.append(n / float(ch))
    thr, minw = 0.88, max(2, int(w * 0.002))
    runs, cur = [], None
    for x in range(cw):
        if ratio[x] > thr:
            cur = [x, x] if cur is None else [cur[0], x]
        else:
            if cur:
                runs.append(cur)
                cur = None
    if cur:
        runs.append(cur)
    merged = []
    for r in runs:
        if merged and r[0] - merged[-1][1] < w * 0.006:
            merged[-1][1] = r[1]
        else:
            merged.append(list(r))
    inner = [r for r in merged if r[0] > w * 0.01 and r[1] < w * 0.99]
    bounds = [0] + [(r[0] + r[1]) // 2 for r in inner] + [w]
    cells = [(bounds[i], bounds[i + 1]) for i in range(len(bounds) - 1)]
    return im, (h, w), [c for c in cells if c[1] - c[0] > w * 0.05]


def cut_views(cfg, paths, name, quiet=False):
    """把设定卡裁成 views/front.jpg、side.jpg、back.jpg。

    设定卡版式：大头 | 正面 | 侧面 | 背面 | 细节列（sheets）
    或：大头 | 正 | 四分之三侧 | 侧 | 背（turnaround）
    两种都取"中间那几格"当三视图。裁不准就返回空 dict，不影响主流程。
    """
    cdir = char_dir(paths, name)
    card = os.path.join(cdir, "char_card.jpg")
    if not os.path.exists(card):
        return {}
    try:
        im, (h, w), cells = _card_panels(card)
    except Exception as e:
        warn("%s 设定卡分格定位失败（不影响出片）：%s" % (name, str(e)[:80]))
        return {}
    if len(cells) < 3:
        warn("%s 设定卡只识别到 %d 格，跳过分角度参考图" % (name, len(cells)))
        return {}
    # 取"中间那几格"当三视图：第 0 格是大头，末格是细节列。
    #实测有 4 格版（大头|正|侧|背，没有细节列）——这时末格本身就是背面，
    # 再切片就会把背面切掉、只剩 3 格而整体跳过（羊大爷的角色卡就是这个版式）。
    mid = cells[1:]
    if len(mid) >= 4:
        mid = mid[-4:] if len(cells) >= 5 else mid[-3:]
    if len(mid) < 3:
        mid = cells[-3:]
    if len(mid) < 3:
        return {}
    vdir = os.path.join(cdir, "views")
    os.makedirs(vdir, exist_ok=True)
    made = {}
    y0, y1 = int(h * 0.02), int(h * 0.62)
    for nm, (x0, x1) in zip(VIEW_NAMES, mid[:3]):
        dst = os.path.join(vdir, nm + ".jpg")
        try:
            crop = im.crop((x0, y0, x1, y1))
            # 裁完缩到长边 1024，喂参考图不必给太大
            sc = 1024.0 / max(crop.size)
            if sc < 1:
                crop = crop.resize((max(1, int(crop.width * sc)),
                                    max(1, int(crop.height * sc))))
            crop.convert("RGB").save(dst, "JPEG", quality=92)
            made[nm] = dst
        except Exception as e:
            warn("%s 裁 %s 失败：%s" % (name, nm, str(e)[:60]))
    if made and not quiet:
        info("%s 已分出角度参考图: %s" % (name, " / ".join(made)))
    return made


def view_for_angle(paths, name, angle):
    """按机位挑角度参考图；没有就回落到 face_ref.jpg。

    只在"确实要看到脸"的机位才用角度图：
    - front / eye / close → 正面
    - side / three_quarter → 侧面（四分之三）
    - back → 背面
    - 顶视/俯视/过肩等拿不准的，一律用 face_ref.jpg（最稳）
    """
    fref = os.path.join(char_dir(paths, name), "face_ref.jpg")
    a = (angle or "").strip().lower()
    pick = None
    if a in ("back", "rear", "from_behind"):
        pick = "back"
    elif a in ("side", "profile", "three_quarter", "3q"):
        pick = "side"
    elif a in ("front", "eye", "close", "closeup", "portrait"):
        # 🔴 优先用 face_ref.jpg（彩色锁脸锚点），不要用 views/front.jpg。
        # 实测：views/front.jpg 是低饱和三视图，配色会被模型学走——
        # 海豹重点色的猫出成虎斑、绿眼睛（ep02 S01/S02/S05 事故）。
        # face_ref.jpg 才是带标准配色的大头锁脸图，脸型/眼睛颜色最准。
        if os.path.exists(fref):
            return fref
        pick = "front"
    else:
        return fref if os.path.exists(fref) else None
    p = os.path.join(char_dir(paths, name), "views", pick + ".jpg")
    if os.path.exists(p):
        return p
    return fref if os.path.exists(fref) else None


def cmd_views(args):
    """从已有设定卡重切角度参考图（改了版式或换了卡之后用）。"""
    cfg, paths = load_project(args.dir)
    names = []
    if args.name:
        names = [args.name]
    else:
        cdir = paths["chars"]
        if os.path.isdir(cdir):
            names = [d for d in sorted(os.listdir(cdir))
                     if os.path.isdir(os.path.join(cdir, d))]
    if not names:
        die("没有可用角色（先跑 char-gen）")
    for n in names:
        made = cut_views(cfg, paths, n)
        if not made:
            print("  %s: 没有可用设定卡，跳过" % n)
    info("完成。角度图在各角色的 views/ 下。")


# 角色设定卡（character sheet）的分格布局。
# 参考的是常见的国漫/游戏角色设定稿：大头 + 多角度 + 表情行 + 细节特写。
# 实测 agnes-image-2.5-flash 能稳定复刻这种排版，且每格人脸一致。
CHAR_CARD_STYLES = {
    "sheets": (
        "Professional character design sheet, multi-panel layout on a pure white background. "
        "Left third: one large head-and-shoulders portrait, facing the viewer. "
        "Center: three full-body turnaround views side by side — front view, side view, back view. "
        "Bottom row: four square expression close-ups — neutral, looking down, angry, faint smile. "
        "Right edge: four small square detail crops — face close-up, hand, sleeve cuff, and one prop. "
        "Every panel shows the identical person: same face, same hairstyle, same costume, same proportions. "
        "Clean semi-realistic rendering, even flat lighting, thin neat panel dividers between panels."
    ),
    "turnaround": (
        "Professional character turnaround sheet, multi-panel layout on a pure white background. "
        "Left third: one large head-and-shoulders portrait. "
        "Center: full-body front view, three-quarter view, side view and back view in one row. "
        "Bottom row: four square expression close-ups — neutral, looking down, angry, faint smile. "
        "Right edge: full-body standing pose. "
        "Every panel shows the identical person: same face, same hairstyle, same costume. "
        "Clean semi-realistic rendering, even flat lighting, thin neat panel dividers."
    ),
}


def make_char_card(cfg, paths, name, face_ref, desc="", outfit="", style="sheets",
                   channel=None):
    """以正脸为参考，生成多格角色设定卡（大头 + 多角度 + 表情 + 细节）。

    face_ref 必须是干净的正脸单图——设定卡里每一格都要靠它保持同一个人。

    channel：留空 = 跟随项目/全局出图通道。但**必须与生成 face_ref 的通道一致**，
    否则两张图是两张脸，卡上的人会对不上锚点。传了 channel 就强制走它。
    """
    base = CHAR_CARD_STYLES.get(style) or CHAR_CARD_STYLES["sheets"]
    # 🔴 动物角色不能写 "East Asian Chinese person"（见 _species_clause 的说明）
    if _is_animal_character(desc):
        base = base.replace("same hairstyle", "same fur pattern and horn shape")
        who = _species_clause(desc)
    else:
        who = "East Asian Chinese person"
    bits = [base, who]
    if desc.strip():
        bits.append("Character details: " + desc.strip() + ".")
    if outfit.strip():
        bits.append("Wearing exactly this outfit in every panel: " + outfit.strip() + ".")
    bits.append("No text, no letters, no captions, no watermark, no signature.")
    prompt = " ".join(bits)
    cdir = char_dir(paths, name)
    out = os.path.join(cdir, "char_card.jpg")
    info("%s 生成角色设定卡 ..." % name)
    raw, _ = agnes_image_generate(cfg, prompt, ref_paths=[face_ref],
                                  size="2K", ratio="1:1", project_paths=paths,
                                  force_channel=channel)
    save_image_bytes(raw, out, have_ffmpeg(cfg))
    info("%s 设定卡 -> assets/characters/%s/char_card.jpg" % (name, name))
    return out


def do_char_gen(cfg, paths, name, desc, with_turnaround=False, outfit="",
                card=True, card_style="sheets", channel=None, force=False):
    """生成角色资产。

    两段式：
      1. 先出一张干净正脸半身照 → source.jpg / face_ref.jpg
         （这张是首帧的锁脸锚点，必须干净、单人、正面）
      2. 再以它为参考出多格角色设定卡 → char_card.jpg
         （大头 + 多角度 + 表情行 + 细节特写，给人看设定用，不参与锁脸）

    channel：None=跟随配置；"agnes"/"gpt-image"/"banana" 可显式指定。
    两段必须同通道，所以先定下 channel 再两段都用它。

    幂等：face_ref.jpg 已存在且描述/服装/通道都没变时直接跳过（**每次重跑都烧额度**）。
    """
    require_agnes_creds(cfg)
    exe = have_ffmpeg(cfg)
    cdir = os.path.join(paths["chars"], name)
    os.makedirs(cdir, exist_ok=True)
    ch = (channel or "").strip() or image_channel(cfg, paths)

    # ── 幂等守卫：已有资产且规格未变就跳过 ──
    meta_p = os.path.join(cdir, "meta.json")
    face_p = os.path.join(cdir, "face_ref.jpg")
    if not force and os.path.exists(face_p) and os.path.exists(meta_p):
        try:
            old = json.load(open(meta_p, encoding="utf-8"))
            same = (old.get("desc") == desc and old.get("outfit") == outfit
                    and old.get("channel") == ch
                    and (not card or bool(old.get("char_card"))))
            if same:
                info("角色 %s 已存在（face_ref.jpg + 设定卡齐全），跳过。--force 可重做" % name)
                return
            info("角色 %s 规格有变化，重新生成" % name)
        except Exception:
            pass

    # 定妆图的服装必须和全片 outfit_en 一致，否则首帧会照着参考图穿错衣服。
    wear = ("Wearing exactly this outfit: %s. " % outfit.strip()) if (outfit or "").strip() else ""
    species = _species_clause(desc)
    if _is_animal_character(desc):
        prompt = ("Character reference portrait of %s: %s. "
                  "%s"
                  "Front-facing half-body, neutral standing pose, clean neutral studio background, "
                  "soft even lighting, photorealistic cinematic look, detailed fur texture, "
                  "sharp animal features. Single character only, plain backdrop, "
                  "no text, no watermark." % (species, desc, wear))
    else:
        prompt = ("Character reference portrait of an East Asian Chinese person: %s. "
                  "%s"
                  "East Asian facial features, black hair, dark eyes, natural East Asian skin tones. "
                  "Front-facing half-body, neutral standing pose, clean neutral studio background, "
                  "soft even lighting, photorealistic cinematic look, natural skin texture, "
                  "sharp facial features. Single person only, plain backdrop, "
                  "no text, no watermark." % (desc, wear))
    info("生成角色形象 %s（通道 %s）..." % (name, ch))
    raw, _ = agnes_image_generate(cfg, prompt, project_paths=paths, force_channel=ch)
    save_image_bytes(raw, os.path.join(cdir, "source.jpg"), exe)
    shutil.copy2(os.path.join(cdir, "source.jpg"), os.path.join(cdir, "face_ref.jpg"))
    if card:
        card_path = make_char_card(cfg, paths, name, os.path.join(cdir, "face_ref.jpg"),
                                   desc=desc, outfit=outfit, style=card_style, channel=ch)
        # 设定卡里已有正/侧/背三视图，裁成独立小图供首帧按机位取用。
        # 裁不出来不影响出片，首帧会照旧用 face_ref.jpg。
        views = cut_views(cfg, paths, name)
    else:
        card_path, views = "", {}
    if with_turnaround:
        make_turnaround(cfg, paths, name)
    save_json(os.path.join(cdir, "meta.json"), {
        "name": name,
        "created": time.strftime("%Y-%m-%d %H:%M:%S"),
        "desc": desc,
        "outfit": outfit,
        "channel": ch,
        "source": "source.jpg",
        "face_ref": "face_ref.jpg",
        "char_card": "char_card.jpg" if card else "",
        "card_style": card_style if card else "",
        "views": {k: os.path.relpath(v, cdir).replace(os.sep, "/")
                  for k, v in (views or {}).items()},
        "rule": "所有首帧一律以 face_ref.jpg 为参考图；禁止用上一段尾帧接力（会累积漂移）",
        "card_rule": "char_card.jpg 是设定稿，给人看造型用；不要拿它当首帧参考图，"
                     "多格排版会污染单镜头构图",
        "channel_rule": "face_ref 与 char_card 必须在同一条出图通道上生成（换通道 = 换脸）",
        "view_rule": "views/ 是从设定卡裁出的角度图，首帧按机位自动取；"
                     "拿不准的机位仍走 face_ref.jpg",
    })
    info("角色资产完成: assets/characters/%s/" % name)


def cmd_char_gen(args):
    cfg, paths = load_project(args.dir)
    name = args.name or "hero"
    desc = args.desc
    outfit = getattr(args, "outfit", "") or ""
    if not desc or not outfit:
        sj = load_json(paths["shots"], {"shots": []})
        for c in sj.get("characters", []):
            if c.get("name") == name:
                desc = desc or c.get("desc_en") or c.get("desc")
                outfit = outfit or c.get("outfit_en") or ""
                break
    if not desc:
        die("缺少 --desc，且 shots.json 的 characters 里没有 %s 的描述" % name)
    style = getattr(args, "card_style", "") or "sheets"
    if style not in CHAR_CARD_STYLES:
        die("--card-style 只能是：%s" % " / ".join(CHAR_CARD_STYLES))
    chan = getattr(args, "channel", "") or ""
    if chan and chan not in IMAGE_CHANNELS:
        die("--channel 只能是：%s" % " / ".join(sorted(IMAGE_CHANNELS)))
    do_char_gen(cfg, paths, name, desc, with_turnaround=args.tri, outfit=outfit,
                card=not getattr(args, "no_card", False), card_style=style,
                channel=chan or None, force=getattr(args, "force", False))


def cmd_char_add(args):
    """已有真人照片：导入为角色资产。"""
    cfg, paths = load_project(args.dir)
    require_agnes_creds(cfg)
    exe = have_ffmpeg(cfg)
    name = args.name
    src = os.path.abspath(args.image)
    if not os.path.exists(src):
        die("图片不存在: " + src)
    cdir = os.path.join(paths["chars"], name)
    os.makedirs(cdir, exist_ok=True)
    shutil.copy2(src, os.path.join(cdir, "source.jpg"))
    shutil.copy2(src, os.path.join(cdir, "face_ref.jpg"))
    info("已导入原图 -> source.jpg / face_ref.jpg（零漂移锚点）")
    prompt = ("Character turnaround sheet: the same person shown in three full-body views side by side — "
              "front, side, back. Identical face, hairstyle and outfit across views. Pure white background, "
              "even flat lighting, full body, orthographic. No text, no watermark.")
    info("生成三视图 ...")
    raw, _ = agnes_image_generate(cfg, prompt, ref_paths=[src], project_paths=paths)
    save_image_bytes(raw, os.path.join(cdir, "turnaround.jpg"), exe)
    save_json(os.path.join(cdir, "meta.json"), {
        "name": name,
        "created": time.strftime("%Y-%m-%d %H:%M:%S"),
        "source": "source.jpg",
        "face_ref": "face_ref.jpg",
        "turnaround": "turnaround.jpg",
        "rule": "所有首帧一律以 face_ref.jpg 为参考图；禁止用上一段尾帧接力（会累积漂移）",
    })
    info("角色资产完成: assets/characters/%s/" % name)


# ----------------------------------------------------------------------------- cast / episodes

def _cast_dir_for(paths, create=False):
    """拿到（必要时创建）共享角色库目录，并写回 project.json 的 cast_dir。"""
    lib = paths.get("cast")
    if lib:
        return lib
    lib = os.path.join(paths["root"], "cast")
    if create:
        os.makedirs(lib, exist_ok=True)
        cfg = load_json(paths["config"], {}) or {}
        cfg["cast_dir"] = "cast"
        save_json(paths["config"], cfg)
        paths["cast"] = lib
        info("已把共享角色库挂到项目内 cast/（project.json cast_dir=cast）")
    return lib


def _copy_char(src_chars, dst_lib, name, force=False):
    s = os.path.join(src_chars, name)
    if not os.path.exists(os.path.join(s, "face_ref.jpg")):
        return False
    d = os.path.join(dst_lib, name)
    if os.path.exists(os.path.join(d, "face_ref.jpg")) and not force:
        info("共享库已有角色 %s，跳过（--force 覆盖）" % name)
        return True
    os.makedirs(d, exist_ok=True)
    for f in ("source.jpg", "face_ref.jpg", "turnaround.jpg", "meta.json"):
        if os.path.exists(os.path.join(s, f)):
            shutil.copy2(os.path.join(s, f), os.path.join(d, f))
    # 设定卡与角度图也要带过去，否则第 2 集得多花一次生图重出
    if os.path.exists(os.path.join(s, "char_card.jpg")):
        shutil.copy2(os.path.join(s, "char_card.jpg"), os.path.join(d, "char_card.jpg"))
    sv = os.path.join(s, "views")
    if os.path.isdir(sv):
        dv = os.path.join(d, "views")
        os.makedirs(dv, exist_ok=True)
        for f in os.listdir(sv):
            if f.lower().endswith((".jpg", ".jpeg", ".png")):
                shutil.copy2(os.path.join(sv, f), os.path.join(dv, f))
    return True


def cmd_cast(args):
    """共享角色库：list / init / push。同一系列多集共用同一张脸。"""
    cfg, paths = load_project(args.dir)
    action = (getattr(args, "action", None) or "list").strip()

    if action == "list":
        names = all_char_names(paths)
        print("本集角色目录: %s" % paths["chars"])
        if paths.get("cast"):
            print("共享角色库:   %s" % paths["cast"])
        else:
            print("共享角色库:   （未挂载，跑一次 cast init 即可启用）")
        lib = os.path.normcase(paths.get("cast") or "\0")
        for n in names:
            d = char_dir(paths, n)
            where = "共享" if os.path.normcase(d).startswith(lib) else "本集"
            print("  %-12s %-4s %s" % (n, where, d))
        if not names:
            print("  （还没有角色）")
        return

    if action == "init":
        info("共享角色库就绪: " + _cast_dir_for(paths, create=True))
        return

    if action == "push":
        lib = _cast_dir_for(paths, create=True)
        if args.name:
            names = [args.name]
        else:
            names = sorted(d for d in os.listdir(paths["chars"])
                           if os.path.isdir(os.path.join(paths["chars"], d)))
        n = 0
        for name in names:
            if _copy_char(paths["chars"], lib, name, force=args.force):
                info("已收入共享库: %s" % name)
                n += 1
        if not n:
            warn("没有可推送的角色（本集 assets/characters/ 为空）")
        return

    die("未知操作: %s（可用 list / init / push）" % action)


def cmd_episode_new(args):
    """在同一系列下新建一集，并自动复用已有角色（同一张脸，不重新生成）。"""
    src = os.path.abspath(args.dir)
    inside = bool(getattr(args, "inside", False))
    if os.path.exists(os.path.join(src, "project.json")):
        if inside:
            # 第 1 集本身就是项目根：新集落在它下面，共享库也建在这里
            series, donor = src, src
        else:
            series, donor = os.path.dirname(src), src
    else:
        series, donor = src, None
        # 系列根下找一集当供体
        if os.path.isdir(series):
            for d in sorted(os.listdir(series)):
                p = os.path.join(series, d)
                if os.path.exists(os.path.join(p, "project.json")):
                    donor = p
                    break

    ep = os.path.join(series, args.name)
    if os.path.exists(os.path.join(ep, "project.json")):
        die("剧集已存在: " + ep)

    os.makedirs(ep, exist_ok=True)
    init_project(ep, args.title or args.name)

    # 建共享库，并把供体那集的角色收进去
    lib = os.path.join(series, "cast")
    os.makedirs(lib, exist_ok=True)
    moved = []
    if donor:
        donor_chars = os.path.join(donor, "assets", "characters")
        if os.path.isdir(donor_chars):
            for n in sorted(os.listdir(donor_chars)):
                if _copy_char(donor_chars, lib, n):
                    moved.append(n)

    cfg = load_json(os.path.join(ep, "project.json"), {}) or {}
    cfg["cast_dir"] = os.path.relpath(lib, ep).replace("\\", "/")
    cfg["series"] = os.path.basename(series.rstrip("/\\"))
    save_json(os.path.join(ep, "project.json"), cfg)

    info("新剧集就绪: " + ep)
    print("  共享角色库: %s" % lib)
    if moved:
        print("  可直接复用角色: " + ", ".join(moved))
        print("  shots.json 里把 char / cast 写成这些名字即可，首帧自动读共享库的脸，不会重生成")
    else:
        print("  还没有可复用角色（第 1 集先做 char-gen / char-add，再跑 cast push）")
    print("  下一步: ac.py story \"%s\" --idea \"...\" --shots 8" % ep)


# ----------------------------------------------------------------------------- props

def _prop_shape_lock(paths, name):
    """读 props/<name>.json 的 shape_lock 字段（道具形态锁定句）。

    🔴 为什么需要：只喂道具参考图 + "Reference photo N is a close-up of tianma"，
    模型并不认识「天麻」，会往自己认识的形状上靠 —— ep06 实测把天麻画成了
    玉米棒（S05）、一堆小土豆（S03）、小萝卜（S01）三种不同东西。
    参考图是唯一事实来源，但**文字必须把形态说到模型不会替换的程度**。
    shape_lock 就是那句「说到位」的话：正向写死 + 排他列举。
    """
    p = os.path.join(paths["props"], str(name) + ".json")
    if not os.path.exists(p):
        return ""
    try:
        d = load_json(p, {})
    except Exception:
        return ""
    return (d.get("shape_lock") or "").strip()


def do_prop_gen(cfg, paths, name, desc, force=False):
    require_agnes_creds(cfg)
    exe = have_ffmpeg(cfg)
    pdir = paths["props"]
    os.makedirs(pdir, exist_ok=True)
    jpg = os.path.join(pdir, name + ".jpg")
    js = os.path.join(pdir, name + ".json")
    # 幂等：已存在且描述没变就跳过
    if not force and os.path.exists(jpg) and os.path.exists(js):
        try:
            old = json.load(open(js, encoding="utf-8"))
            if old.get("desc") == desc:
                info("道具 %s 已存在，跳过。--force 可重做" % name)
                return
        except Exception:
            pass
    prompt = ("Product-style reference image of a single prop: %s. "
              "Centered, whole object in frame, clean neutral background, soft studio lighting, "
              "photorealistic, high detail, no text, no watermark, no people." % desc)
    info("生成道具 %s ..." % name)
    raw, _ = agnes_image_generate(cfg, prompt, project_paths=paths)
    save_image_bytes(raw, jpg, exe)
    save_json(js, {
        "name": name, "desc": desc, "created": time.strftime("%Y-%m-%d %H:%M:%S"),
    })
    info("道具资产 -> assets/props/%s.jpg" % name)


def cmd_prop_gen(args):
    cfg, paths = load_project(args.dir)
    name = args.name
    desc = args.desc
    if not desc:
        sj = load_json(paths["shots"], {"shots": []})
        for p in sj.get("props", []):
            if p.get("name") == name:
                desc = p.get("desc_en") or p.get("desc")
                break
    if not desc:
        die("缺少 --desc，且 shots.json 的 props 里没有 %s 的描述" % name)
    do_prop_gen(cfg, paths, name, desc, force=getattr(args, "force", False))


# ----------------------------------------------------------------------------- scenes

def _first_sentence(text):
    t = (text or "").strip()
    for sep in (". ", "。", "! ", "? "):
        if sep in t:
            return t.split(sep)[0]
    return t


def scene_key(shot):
    """同一场景只生成一张场景板；镜头只换机位，不换布景。"""
    sc = shot.get("scene") or {}
    sid = (sc.get("id") or "").strip()
    if sid:
        return re.sub(r"[^\w\-]+", "_", sid)
    place = (sc.get("place") or sc.get("slug") or "scene").strip()
    for suffix in ("靠窗桌", "柜台", "门口", "店内", "内景", "外景"):
        place = place.replace(suffix, "")
    place = re.sub(r"[^\w\-]+", "_", place)
    return place or "scene"


def angle_key(shot):
    """场景 × 机位：同一机位共用一张板，板名 shop__table。"""
    ang = (shot.get("angle") or "wide").strip()
    ang = re.sub(r"[^\w\-]+", "_", ang) or "wide"
    return scene_key(shot) + "__" + ang


def plate_for(paths, shot, ignore_skip=False):
    """本镜该用哪张场景板。

    🔴 2026-11-09：新增 plate_mode 中间档，解决 `no_plate` 二选一的困境。
      给整板 = 把凳子/面碗/门口街景一起递给模型（模型照抄 → 坐下、面条、户外）；
      不给板 = 连「还是同一家店」这个锚也丢了（背景变成另一间店、只剩一只猫）。
      plate_mode="crop" 给的是只保留墙面 / 灯笼 / 菜单牌的上半幅裁板，
      由 `ac.py scene-crop` 生成，文件名 `<场景>__<机位>__crop.jpg`。

    - "none"（或 shot.no_plate=True）→ 不给板
    - "crop"  → 优先裁板；缺了退回整板并告警，不会静默降级
    - 其它 / 不写 → 原有行为（本机位板 → __wide → 场景名老文件）

    ignore_skip=True：忽略 no_plate / plate_mode，只回答「这个机位有没有板」。
    给 frame.mode=plate（空镜）和 audit 资产清单用，避免它们误报缺板。
    """
    mode = (shot.get("plate_mode") or "").strip().lower()
    if not ignore_skip and (shot.get("no_plate") or mode == "none"):
        return None
    key = angle_key(shot)
    if mode == "crop":
        p = os.path.join(paths["scenes"], key + "__crop.jpg")
        if os.path.exists(p):
            return p
        warn("%s 要裁板但 %s__crop.jpg 不存在，退回整板（先跑 ac.py scene-crop）"
             % (shot.get("id", ""), key))
    for name in (key, scene_key(shot) + "__wide", scene_key(shot)):
        p = os.path.join(paths["scenes"], name + ".jpg")
        if os.path.exists(p):
            return p
    return None


def do_scenes(cfg, paths, force=False):
    """按「场景 × 机位」生成空场景板：同一场景共享一套陈设，只换机位。"""
    require_agnes_creds(cfg)
    exe = have_ffmpeg(cfg)
    shots = load_json(paths["shots"])["shots"]
    os.makedirs(paths["scenes"], exist_ok=True)

    groups = {}
    for s in shots:
        if s.get("reuse"):
            continue
        key = scene_key(s)
        ang = (s.get("angle") or "wide").strip() or "wide"
        g = groups.setdefault(key, {"scene": s.get("scene") or {}, "angles": {}})
        g["angles"].setdefault(ang, []).append(s["id"])
        if len((s.get("scene") or {}).get("set") or []) > len(g["scene"].get("set") or []):
            g["scene"] = s.get("scene") or {}

    made = 0
    todo = []
    # 场景风格锚：项目 project.json 的 scene_anchor 优先，其次全局配置，最后按室内/室外自动选
    for key, g in groups.items():
        anchor = scene_anchor(cfg, paths, {"scene": g.get("scene") or {}})
        sc = g["scene"]
        setlist = sc.get("set") or scene_set_for(sc.get("place"), sc.get("id"))
        place = sc.get("place") or ""
        time_ = sc.get("time") or "night"
        weather = sc.get("weather") or ""
        light = sc.get("light") or "warm interior light"
        angles = sc.get("angles") or {}
        order = sorted(g["angles"].keys(), key=lambda a: (a != "wide", a))
        wide_dst = os.path.join(paths["scenes"], key + "__wide.jpg")
        for ang in order:
            dst = os.path.join(paths["scenes"], angle_key({"scene": {"id": key}, "angle": ang}) + ".jpg")
            if os.path.exists(dst) and not force:
                info("场景板 %s/%s 已存在，跳过" % (key, ang))
                continue
            desc = angles.get(ang) or DEFAULT_ANGLES.get(ang, ang.replace("-", " "))
            if setlist:
                set_clause = ("Set dressing that MUST all be present and stay identical across every shot "
                              "of this location: %s. " % ", ".join(setlist))
            else:
                # 没写 set 时不要塞任何具体道具：模型会把不属于本片的碗/锅/菜单牌画进来
                set_clause = ("Set dressing must be plain, believable and specific to this location as described; "
                              "do not invent props, food or signage that the description does not imply. ")
            render = ANIMAL_SCENE_ANCHOR if is_animal_project(cfg, paths) else ""
            prompt = (
                "Empty location plate, no people at all. %s"
                "%s"
                "%s"
                "Camera: %s. Time: %s, %s. Lighting: %s. Location: %s. "
                "Cinematic realism, 35mm lens, natural depth of field, vertical composition. "
                "ONE single continuous full-frame photograph of ONE room from ONE camera position - "
                "no collage, no grid, no split panels, no borders, no multiple views stacked together. "
                "No people, no hands, no readable text or lettering on signs (blank signboards), no watermark."
                % (anchor, render, set_clause, desc, time_, weather, light, place)
            )
            # 不拿别的机位板当参考：模型会直接抄那张的机位，导致所有机位长得一样。
            refs = []
            if ang != "wide":
                prompt += (" This is a DIFFERENT camera position of the same shop described above: "
                           "keep every set-dressing item on the list, but do not repeat the entrance "
                           "establishing viewpoint — reframe from the position stated in Camera.")
            todo.append((key, ang, dst, prompt, list(g["angles"][ang])))

    # 🔴 并发出图（2026-11-12）：串行实测 **10 分钟一张**，13 张板要两个多小时，
    #    20 张首帧又是三个多小时——当晚就是卡在这儿。Agnes 出图接口没有硬并发限制，
    #    3 路稳定。并发数走 `project.json` 的 `agnes.image_jobs`（默认 3），
    #    不要和视频的 `video.tier_slots`（账号并发）混为一谈。
    if todo:
        jobs = int((cfg.get("agnes") or {}).get("image_jobs") or 3)
        from concurrent.futures import ThreadPoolExecutor, as_completed

        def _one(t):
            k, ang, dst, prompt, ids = t
            info("生成场景板 %s/%s（%d 镜：%s）..." % (k, ang, len(ids), "、".join(ids)))
            raw, _ = agnes_image_generate(cfg, prompt, ref_paths=[], project_paths=paths)
            save_image_bytes(raw, dst, exe)
            return "%s/%s" % (k, ang)

        if jobs <= 1:
            for t in todo:
                try:
                    info("场景板完成 %s" % _one(t))
                    made += 1
                except BaseException as e:
                    warn("场景板 %s/%s 失败：%s" % (t[0], t[1], e))
        else:
            with ThreadPoolExecutor(max_workers=jobs) as pool:
                futs = {pool.submit(_one, t): t for t in todo}
                for f in as_completed(futs):
                    t = futs[f]
                    try:
                        info("场景板完成 %s" % f.result())
                        made += 1
                    except BaseException as e:
                        warn("场景板 %s/%s 失败：%s" % (t[0], t[1], e))
    n_plates = sum(len(g["angles"]) for g in groups.values())
    info("场景板 %d/%d 张 -> assets/scenes/（%d 个场景）" % (made, n_plates, len(groups)))


def cmd_scene_gen(args):
    cfg, paths = load_project(args.dir)
    do_scenes(cfg, paths, force=args.force)


def do_scene_crop(paths, out_dir=None, keep=0.46, side=0.08, force=False):
    """把场景板裁成「只留墙面 / 灯笼 / 菜单牌」的上半幅。

    🔴 2026-11-09：场景板是整间店的照片，画面里全是方桌、木凳、面碗、
       敞开的门口街景；`ac.py` 给板时又写死「furniture / set dressing / props
       全部照抄」，模型就照着把凳子和碗搬进首帧，双人镜必然坐下、面馆必然出面条。
       裁掉下半幅后，板仍能提供「还是同一家店」的墙、灯、菜单牌，但不再递家具。

    用法：shot.plate_mode = "crop"，plate_for() 会优先找 `<场景>__<机位>__crop.jpg`。
    """
    from PIL import Image
    src = paths["scenes"]
    dst = os.path.abspath(out_dir) if out_dir else src
    os.makedirs(dst, exist_ok=True)
    keep = max(0.30, min(0.90, float(keep)))
    side = max(0.0, min(0.30, float(side)))
    made = []
    for name in sorted(os.listdir(src)):
        if not name.lower().endswith((".jpg", ".jpeg", ".png")):
            continue
        out = os.path.join(dst, os.path.splitext(name)[0] + "__crop.jpg")
        if name.endswith("__crop.jpg"):
            continue
        if os.path.exists(out) and not force:
            continue
        im = Image.open(os.path.join(src, name)).convert("RGB")
        w, h = im.size
        box = (int(w * side), 0, int(w * (1 - side)), int(h * keep))
        im.crop(box).save(out, quality=92)
        made.append(os.path.basename(out))
    return made


def cmd_scene_crop(args):
    cfg, paths = load_project(args.dir)
    made = do_scene_crop(paths, out_dir=args.out, keep=args.keep,
                         side=args.side, force=args.force)
    info("场景裁板生成 %d 张%s" % (
        len(made),
        ("：" + "、".join(made[:6]) + ("…" if len(made) > 6 else "")) if made
        else "（已存在，加 --force 覆盖）"))


# ----------------------------------------------------------------------------- frames

# ================================================================
# 时长估算 + 三类正文声明（v2.0.0，借鉴 PRINTFILM）
# ================================================================
# 🔴 为什么要有这两个东西
#
# ep07 实测：29 个有台词镜头，台词开口时间集中在 3.5-6.8 秒 ——
# 也就是说每个镜头前面先静着看 4-6 秒动作，然后才说话，
# 全片累计 100 多秒无声等待。用户看完只说了一句「冗长」。
#
# 病根是「整镜只给一个 duration」：时长了，台词就得等；时长短了，台词被切。
# 解法两条：
#   ① 时长按台词字数算（estimate_narration_duration）
#   ② 每镜声明 kind（visual / dialogue / vo），把声画契约写进提示词
#
# ⚠️ 语速这个值要按内容调：
#    喜剧短剧偏快 → 4.2-4.5 字/秒
#    科普口播慢速 → 3.0-3.5 字/秒
#    （PRINTFILM 文档里「5 字/秒」是估算用，「3 字/秒」是提示模型放慢用，别混）
NARRATION_CPS = 4.2

# 🔴 台词字数阈值 —— 全 skill 唯一真源（2026-11-12 从 do_logic_check 提上来）。
#    35 字是舒适区，45 字是红线，一镜总共最多 60 字。
#    「不是角色对白」的台词（VO / 新闻播报 / 画外音）可以更长：
#    有字幕兜底，观众读得到，不受「一口气说不完」的限制。
#    🔴 以前这两套阈值散在两处（do_logic_check 一套、check_pacing 一套），
#       两边的口径和豁免规则都不一样 —— 于是「45 字红线」在 lines 格式下
#       一条都报不出来，VO 旁白又在两个地方得出相反结论。
LINE_IDEAL = 35
LINE_RED = 45
LONG_LINE_OK = ("anchor", "VO", "news", "announcer", "reporter")

# 剪辑节奏六式（借鉴 PRINTFILM 的 dramaEditRhythm）：
# 给「无台词镜」按情绪段落分配时长，而不是一律 3/4/6 秒。
# 权重会归一化到 2-7 秒区间，循环取用。
RHYTHM_PRESETS = {
    "breath":         ([3, 5, 4, 3],    "呼吸式：缓入—展开—回落，建立与抒情"),
    "heartbeat":      ([2, 2, 3, 2, 4], "心跳式：短促加速，冲突与对峙"),
    "wave":           ([3, 4, 5, 6, 3], "海浪式：层层推高再泄力，高潮戏"),
    "elastic":        ([2, 6, 2, 3],    "弹性时间：关键动作拉长，其余压缩"),
    "pulse":          ([3, 3, 3, 3],    "脉冲式：规律跳动，卡点与群像"),
    "silence_hammer": ([5, 2, 6],       "静默锤击：蓄势静场后猛切，反转"),
}

VISUAL_KINDS = ("visual", "empty", "plate", "broll", "silent")
VO_SPEAKERS = ("vo", "narrator", "narration", "画外", "旁白", "画外音")


def estimate_narration_duration(text, cps=None, lo=2, hi=12):
    """按字数估算一句台词需要多少秒（不含起势和收尾）。"""
    clean = re.sub(r"\s+", "", str(text or "").strip())
    clean = re.sub(r"^【[^】]*】", "", clean).strip()
    if not clean:
        return lo
    cps = cps or NARRATION_CPS
    secs = int(math.ceil(len(clean) / float(cps))) + 1   # +1 留半拍呼吸
    return max(lo, min(hi, secs))


def estimate_visual_duration(text, lo=2, hi=8):
    """纯画面镜按信息量给时长：<20 字 3s，<50 字 4s，再长 6s。"""
    clean = str(text or "").strip()
    if len(clean) < 20:
        return max(lo, 3)
    if len(clean) < 50:
        return 4
    return min(hi, 6)


def shot_line_items(shot):
    """这一镜的**每一句**台词 + 说话人，返回 [(台词, speaker), ...]。

    🔴 2026-11-12：真实项目的镜头表主流写法是
       `"lines": [{"speaker": ..., "line": ...}]`
       （实测 huangjing 25/29 镜、maoge ep13 35/36 镜是这个格式），
       说话人在**每条台词里**，不在镜头顶层。
       以前长台词检查只读镜头顶层的 `line`，于是 lines 格式的镜头
       一条都检查不到 —— 45 字红线形同虚设，VO/旁白豁免也失效。
    """
    items = []
    for x in (shot.get("lines") or []):
        if isinstance(x, dict):
            v = str(x.get("line") or x.get("text") or "").strip()
            spk = str(x.get("speaker") or "").strip()
        else:
            v = str(x or "").strip()
            spk = ""
        if v:
            items.append((v, spk))
    one = str(shot.get("line") or "").strip()
    if one and one not in [v for v, _ in items]:
        items.append((one, str(shot.get("speaker") or "").strip()))
    return items


def shot_lines(shot):
    """这一镜的全部台词：兼容 line 字符串与 lines 数组（2026-11-12）。

    🔴 以前 retime / 台词检查只读 `line`，而镜头表写的是
    `"lines": [{"speaker":..., "line":...}]` —— 于是「一句 12 字给 6.5 秒」
    这种问题一条都报不出来，成片被用户说「节奏普遍太慢」。
    """
    return [v for v, _ in shot_line_items(shot)]


def shot_words(shot):
    """这一镜台词的汉字数（不含标点）。"""
    return sum(len(re.sub(r"[^\u4e00-\u9fff]", "", x)) for x in shot_lines(shot))


# 🔴 长镜头模式（2026-11-13）：Seedance 2.5 一镜可到 30 秒，原生生成声音。
#    短剧的节奏假设是「镜长 = 台词念完的时间 + 1 秒」，在长镜头上不成立：
#    · 30 秒做菜长镜里只有 10 秒说话，另外 20 秒是戏（揉面、擀面、浇头）；
#    · 门禁在单镜 >17 秒时存在逻辑死结 —— 密度阈值 2.2 字/秒逼每镜说满 60 字，
#      60 字按 4.2 字/秒只要 16 秒，26 秒的镜立刻又被判「多出 10 秒是空等」，
#      两条规则永远无法同时满足。
#    所以长镜头项目走另一套阈值：**镜长由剧情动作决定**，台词只卡「念得完」这一头。
PACING_LONG = {
    "dens_min": 1.6,        # 全片语速下限（长镜头项目对白本来就少）
    "words_max": 90,        # 一镜最多说多少字
    "silent_cap": 30.0,     # 空镜（纯动作）最长多少秒
    "first_talk_slack": 30.0,# 首镜有台词时上限（长镜头首镜要用来建立空间）
    "first_silent_cap": 12.0,# 首镜无台词时上限
    "need_slack": 3.0,      # 台词念不完的容差
}


def check_pacing(shots, issues, warns, long_shot=False):
    """节奏体检：台词密度 / 空等 / 空镜连排 / 十秒静默 / 首镜钩子（2026-11-12）。

    对应 ai-video-pipeline/references/pacing_and_continuity.md。
    用户原话：「对话慢斯斯的没有感觉」「节奏普遍太慢」——
    根因是镜头时长比台词长太多，逐镜看着都合理，连起来就拖。

    🔴 long_shot=True 时走 PACING_LONG 阈值（Seedance 2.5 等 30 秒长镜头模型）。
    """
    timeline = []
    t = 0.0
    prev_silent = False
    words_max = int(PACING_LONG["words_max"] if long_shot else 60)
    dens_min = float(PACING_LONG["dens_min"] if long_shot else 2.2)
    for s in shots:
        sid = s.get("id") or "?"
        words = shot_words(s)
        try:
            dur = float(s.get("duration") or 0)
        except (TypeError, ValueError):
            dur = 0.0
        timeline.append((sid, t, t + dur, words))
        t += dur
        need = int(math.ceil(words / float(NARRATION_CPS))) + 1 if words else 0

        top_spk = (s.get("speaker") or "").strip()
        for l, spk in shot_line_items(s):
            n = len(re.sub(r"[^\u4e00-\u9fff]", "", l))
            # 🔴 豁免跟 do_logic_check 一致：VO / 新闻播报 / 画外音可以长
            #    （有字幕兜底）。以前两处口径不同，同一句台词在两个检查里
            #    得出相反结论。
            if (spk or top_spk) in LONG_LINE_OK:
                continue
            if n > LINE_RED:
                issues.append("%s 台词「%s」%d 字，超过 %d 字上限；拆句"
                              % (sid, l, n, LINE_RED))
            elif n > LINE_IDEAL:
                warns.append("%s 台词「%s」%d 字，偏长，配音容易赶" % (sid, l, n))
        if words > words_max:
            issues.append("%s 一镜说了 %d 字，超过 %d 字；必须拆镜" % (sid, words, words_max))

        if words:
            if long_shot:
                # 长镜头：镜长由剧情动作决定，只卡「台词念不完」这一头。
                if dur < need - 0.3:
                    warns.append("%s 时长 %gs 比台词需要的 %gs 还短，容易赶词" % (sid, dur, need))
            else:
                if dur > need + 1.0:
                    issues.append(
                        "%s 时长 %gs，台词 %d 字按 %.1f 字/秒只需 %gs —— 多出 %gs 是空等，"
                        "模型还会自己加戏。改成 %gs（ac.py retime 可自动算）"
                        % (sid, dur, words, NARRATION_CPS, need, dur - need, need))
                elif dur < need - 0.3:
                    warns.append("%s 时长 %gs 比台词需要的 %gs 还短，容易赶词" % (sid, dur, need))
            prev_silent = False
        else:
            # 🔴 末镜例外（2026-11-12）：收尾镜常是「无声的动作 + 留白」（把匾架上、退后半步、
            #    镜头后拉），3 秒根本演不完。用户当时的话是「末尾的结果往往也很突然」——
            #    掐到 3 秒只会更突然。末镜上限放到 8 秒，中间的空镜仍是 3 秒。
            #    长镜头模式：纯动作镜（做菜、摔碗、撕面）是设计，���限放到 30 秒。
            if long_shot:
                cap = PACING_LONG["silent_cap"]
            else:
                cap = 8.0 if s is shots[-1] else 3.0
            if dur > cap:
                issues.append("%s 是空镜但给了 %gs（上限 %.0f 秒），压到 2-3 秒或补一句台词"
                              % (sid, dur, cap))
            if prev_silent:
                issues.append("%s 和上一镜连续两个空镜，会被当成过场；补台词或删一镜" % sid)
            prev_silent = True

    # 十秒静默窗口。🔴 长镜头模式：单镜 26-30 秒时「本镜中段 10 秒没台词」是
    #    这一镜的正常结构（前半句、后半句、中间一段动作），不能按短剧口径报。
    #    改判：只有**连续两镜都没台词**才算真的冷场。
    if long_shot:
        for i in range(1, len(timeline)):
            if not timeline[i][3] and not timeline[i - 1][3]:
                issues.append("%s 和 %s 连续两镜没有台词，观众会划走；至少给其中一镜补一句"
                              % (timeline[i - 1][0], timeline[i][0]))
                break
    else:
        for sid, st, en, _w in timeline:
            mid = (st + en) / 2.0
            window = [x for x in timeline if x[1] < mid + 5.0 and x[2] > mid - 5.0]
            if window and not any(x[3] for x in window):
                issues.append("第 %.0f-%.0f 秒有 10 秒没人说话，观众会划走；至少塞一句" % (mid - 5, mid + 5))
                break

    total = timeline[-1][2] if timeline else 0.0
    total_words = sum(x[3] for x in timeline)
    if total > 0:
        dens = total_words / total
        if dens < dens_min:
            warns.append("全片 %d 字 / %.0f 秒 = %.2f 字/秒，低于 %.1f；每 10 秒该有 25-30 个字"
                         % (total_words, total, dens, dens_min))

    if shots:
        d0 = float(shots[0].get("duration") or 0)
        # 🔴 首镜该多长，看的是「第一句话什么时候出口」，不是总时长。
        #    有台词的钩子镜，台词本身就是钩子，5-6 秒（16-20 字）是正常的；
        #    真正该报的是「没台词还硬拖」和「超过 7 秒还没说完」。
        if shot_lines(shots[0]):
            # 长镜头：首镜的钩子在前 3 秒就要出现，后面留白是戏，不是空等。
            cap = (PACING_LONG["first_talk_slack"] + 1.0) if long_shot else 7.0
            if d0 > cap:
                issues.append("首镜 %gs，第一句话之后还有大段空白；压到「台词长度+1」以内" % d0)
        else:
            cap = PACING_LONG["first_silent_cap"] if long_shot else 4.0
            if d0 > cap:
                issues.append("首镜 %gs 没有台词，钩子要在 2 秒内出现；压到 3 秒" % d0)
        if not shot_lines(shots[0]):
            act = (shots[0].get("action") or "") + (shots[0].get("video_prompt") or "")
            if not any(w in act for w in ("摔", "推", "抓", "塞", "递", "抬眼", "转身", "拔", "掰", "按", "掀")):
                warns.append("首镜没有台词也没有强动作，开场容易滑走")


def suggest_shot_duration(shot):
    """建议时长：有台词 = ceil(字数/4.2)+1；无台词 ≤3 秒（见 pacing_and_continuity.md）。

    🔴 2026-11-12 改口径：原来是「起势 1.2 + 台词 + 收尾 0.6」≈ 台词+1.8，
       但 estimate 本身已含 +1 的呼吸，两者叠加又给多 1 秒，正是「慢」的来源。
       现在直接 = ceil(字数/4.2) + 1，容差 -0.3~+1.0，检查端按这个卡。
    """
    words = shot_words(shot)
    if words:
        return float(int(math.ceil(words / float(NARRATION_CPS))) + 1)
    return min(3.0, float(estimate_visual_duration(shot.get("action") or "")))


def shot_kind(shot):
    """本镜属于哪一类：visual（无台词）/ dialogue（对白）/ vo（旁白）。

    镜头里显式写 kind 可以覆盖自动推导。
    """
    explicit = str(shot.get("kind") or "").strip().lower()
    if explicit:
        return explicit
    if not str(shot.get("line") or "").strip():
        return "visual"
    spk = str(shot.get("speaker") or "").strip().lower()
    if spk in VO_SPEAKERS:
        return "vo"
    return "dialogue"


def _load_style_block(paths):
    """读项目根目录的 style.md / camera.md，外置画风与运镜偏好（v2.0.0）。

    🔴 以前风格和运镜硬编码在 make_ep0N.py 里，换个题材就要复制一整个生成器。
       现在把这两块抽成纯文本，改风格不用改代码。
       （借鉴 PRINTFILM 的 AgentSkill：用户可上传 markdown 导演手册注入生成）
    """
    out = []
    for fn in ("style.md", "camera.md"):
        p = os.path.join(paths.get("root") or "", fn)
        if not p or not os.path.exists(p):
            continue
        try:
            txt = io.open(p, encoding="utf-8").read().strip()
        except Exception:
            continue
        if txt:
            out.append(txt.replace("\r", " ").replace("\n", " "))
    return (" " + " ".join(out)) if out else ""


def _voice_clause(shot):
    """声画契约：告诉模型这一镜要不要说话、要不要对口型。

    🔴 空镜被念、该说话时不说，根因都是提示词里只有画面描述，
       没有「这段配音 / 不配音」的显式声明。
    """
    kind = shot_kind(shot)
    if kind in VISUAL_KINDS:
        return (" VOICE CONTRACT: this shot is a SILENT VISUAL ONLY — no dialogue, no voice-over, "
                "nobody speaks, no lip movement, no mouthing words. Only ambient sound and music. "
                "Do NOT add any speech or narration.")
    if kind == "vo":
        return (" VOICE CONTRACT: a VOICE-OVER narration is heard off-screen in this shot — "
                "the on-screen character does NOT move their lips and does NOT mouth the words; "
                "keep the mouth relaxed and closed.")
    return (" VOICE CONTRACT: this shot contains spoken DIALOGUE — the speaking character moves "
            "their lips and jaw in precise lip-sync with the spoken line, natural Mandarin mouth "
            "shapes, while the other characters stay silent and listen.")


FACE_LOCK = (" Keep the face, identity, hairstyle and body proportions exactly as in the reference image; "
             "same person, no morphing, no identity drift.")

# ---------------------------------------------------------------- 尾帧 + 角色 + 场景：多图接力
# link="prev-ref" 用的词。和旧的 link="prev" 有本质区别：
#   prev      = 把上一镜视频尾帧**直接拷贝**成本镜首帧，一次生图接口都不调（无脸特写专用）
#   prev-ref  = 把上一镜视频尾帧当成**一张参考图**，与角色脸、场景板一起送进生图接口，
#              重新生成本镜首帧。动作/物件位置/光线接续上一镜，脸和房间由参考图锁住，不会漂。
LINK_REF_WORD = "prev-ref"

# 追加在提示词末尾、并在 refs 末尾追加尾帧之后使用。
# 编号动态算：refs 里已有人脸图、道具图、场景板，尾帧是最后一张。
# 纯正向，避免否定句把被排除的东西召出来。
CHAIN_CONTINUITY = (
    " Reference photo %d is the final frame of the shot immediately before this one. "
    "This new shot continues from that exact moment in the same room: the same people stand or sit "
    "in the same places, the same objects rest on the same surfaces, the same light falls from the "
    "same direction, and every hand keeps the position it had at the end of that frame. "
    "The action described above begins from that held position and moves forward. "
    "Each person's face, hair and clothing come from their own character reference photos above, "
    "and the walls, furniture and lighting come from the location plate. "
    "Those identity and location references stay authoritative for the whole shot. "
    "This is one continuous static frame, a single moment, with a clean image."
)


def _paws_clause(shot, chars):
    """按角色分别声明「手是爪子还是人手」。

    🔴 坑（实测 ep05 S18）：原来这句是**无条件**追加的
       「Every character's hands are furry animal paws」，
       但画面里可能有真人（老乡夫妇）。它和真人声明
       「human hands with human fingers」正面打架，
       模型两边各取一半 → 把真人画成了兽脸。
       修法：人和动物分开声明；全是动物才用原来那句。
    """
    cast = shot.get("cast") or ([shot.get("char")] if shot.get("char") else [])
    humans, animals = [], []
    for name in cast:
        if not name:
            continue
        c = (chars or {}).get(name) or {}
        dsc = (c.get("desc_en") or c.get("desc") or "").strip()
        if dsc and _is_human_character(dsc):
            humans.append(name)
        else:
            animals.append(name)
    if humans and animals:
        return (" The %s %s show visible hands: they are furry animal paws with the same fur "
                "colour as the rest of that character, never human fingers or human skin. "
                "The %s %s show visible hands: they are human hands with human fingers and "
                "human skin, never paws, never fur. The two kinds of hands must not be mixed "
                "up and must not be blended together."
                % (" and ".join(animals), " and ".join(animals),
                   " and ".join(humans), " and ".join(humans)))
    if humans and not animals:
        # 🔴 全真人镜（本镜没有动物角色）：不写 "never paws, never fur"——
        #    这类否定词会把 paws/fur 的概念引进提示词，真人片反而容易被顶成兽形。
        #    纯正向描述人手的特征即可。
        return (" Every character's visible hands are human hands with human fingers, "
                "true-to-life human skin and natural knuckles.")
    if humans:
        return (" Every character's visible hands are human hands with human fingers and "
                "human skin, never paws, never fur, never animal fingers.")
    if animals:
        return (" Every character's visible hands are furry animal paws with the same fur "
                "colour as the rest of that character, never human fingers or human skin.")
    return ""


def _paws_only_clause(shot, chars):
    """极近景（不露脸）的白名单句：只允许爪子/前臂/道具入画。

    🔴 坑（实测 ep05 S06）：这一镜的设计是「特写挖土，只露两只爪子」，
       但 skill 自动追加的「Headcount exactly 2, these are the only bodies visible」
       + 「两人相对而立、视线交汇」把构图顶成了站立双人镜。
       修法：shot.no_faces = true 时，走这一套极近景白名单——
       不喂人脸参考图（没有脸要锁）、不追加站位句、只声明爪子不许变成人手。
    """
    cast = [c for c in (shot.get("cast") or []) if c]
    humans, animals = [], []
    for name in cast:
        c = (chars or {}).get(name) or {}
        dsc = (c.get("desc_en") or c.get("desc") or "").strip()
        if dsc and _is_human_character(dsc):
            humans.append(name)
        else:
            animals.append(name)
    if humans and animals:
        hand_rule = ("The %s contribute furry animal paws with the same fur colour as the rest of "
                     "that character; the %s contribute human hands with human fingers and human "
                     "skin. The two kinds of hands must not be mixed up."
                     % (" and ".join(animals), " and ".join(humans)))
    elif humans:
        hand_rule = ("Every visible hand is a human hand with human fingers and human skin, "
                     "never paws, never fur.")
    else:
        hand_rule = ("Every visible hand is a furry animal paw with the same fur colour as the "
                     "rest of that character, never human fingers or human skin.")
    # 🔴 坑（2026-11-08 ep19 实测）：这里原来把「刚挖出的植物、泥土和草」写死进
    #    通用函数，任何 no_faces 镜（做菜、端盘、修表…）都会被带成户外挖土画面。
    #    改成：默认中性句 + 允许镜头表用 shot.paws_context 指定本镜该出现什么。
    #    纯正向描述，不写「不要泥土」这类否定词（否定反而会激活概念）。
    ctx = (shot.get("paws_context") or "").strip()
    if not ctx:
        ctx = ("the frame contains ONLY furry paws, forearms, the immediate work surface "
               "and the objects named above")
    # 🔴 同上：不再写「no faces / no heads」这类否定句，纯正向说明画框被爪子填满
    return (" Extreme close-up on the hands: " + ctx +
            ". The camera stays tight on the work surface, with the paws and forearms "
            "cropped at the wrist and the elbow so they fill the whole frame. " + hand_rule)


def _position_clause(shot):
    """人物站位兜底：提示词没写左右，就按 cast 顺序补一句。

    两人：先出场的在画左三分之一，第二人在画右三分之一，摄影机同在轴线一侧。
    一人：略偏左，视线方向留空间。已经写过 left/right 的不重复加。

    坑（实测）：判断「提示词里已经写了站位」时，不能只认 "on the left"——
    "in the LEFT third" 也算。漏判会让这里再追加一句
    "side by side ... both fully visible from the waist up"，
    和过肩镜（只露肩、半身）设定自相矛盾，模型就会多画出一个完整的人。
    """
    prompt = (shot.get("frame") or {}).get("prompt") or ""
    low = prompt.lower()
    # 🔴 坑（2026-11-08 ep19 实测）：这套兜底句写死「两人等距、面对面交谈」，
    #    会把「顾客坐方凳 / 老板站着」压成两个等高等距的站立半身（凳子全空）。
    #    镜头表若已用 Staging 写死左右 + 坐站，给 position_lock=True 关掉兜底。
    if shot.get("position_lock"):
        return ""
    has_staging = any(k in low for k in ("left third", "right third", "on the left", "on the right",
                                         "left side of frame", "right side of frame",
                                         "in the left", "in the right", "left third of", "right third of"))
    cast = shot.get("cast") or [shot.get("char")]
    cast = [c for c in cast if c]
    if len(cast) >= 2:
        # 🔴 对话镜必须写清「两人相对、视线交汇」（实测 ep03 踩过）。
        #    只写左右站位的话，模型会把两个人都摆成侧对镜头、面朝观众，
        #    于是「猫哥要帮大爷」这种戏看着像两个人在各自看风景。
        #    所以：站位写过就只补「相对而立」这段，没写过才连站位一起补。
        facing = (" The two characters face each other in a natural three-quarter profile: "
                  "the nearer shoulder of each character points toward the other, "
                  "their eyes meet on each other's face, and neither one looks at the camera. "
                  "They are clearly engaged in a conversation, not standing side by side.")
        if has_staging:
            return (" Composition: the two characters are staged on opposite sides of the frame "
                    "at the same distance from the lens, camera on one side of the axis only — "
                    "do not cross the line or mirror the staging." + facing)
        return (" Composition: %s is placed on the LEFT third of the frame, %s on the RIGHT third, "
                "both at the same distance from the lens, camera on one side of the axis only — "
                "do not cross the line or mirror the staging." % (cast[0], cast[1]) + facing)
    if has_staging:
        return ""
    if cast:
        return (" Composition: %s is placed slightly LEFT of centre, angled into the frame with empty space "
                "in the direction of their gaze; camera at eye level." % cast[0])
    return ""


def _cast_clause(shot, chars):
    """画面人物白名单 + 服装锁定。

    两个坑（实测）：
    1) 写成 "no other customers / no duplicated person" 这类否定句，反而会把被否定的东西画出来；
       所以这里只做“正面点名 + 明确人数”，空位一律用“是空的”这种陈述句。
    2) 过肩镜头里前景那个人的脸根本看不见，却把它的 face_ref 一起喂进去，模型会照着参考图
       在画面别处再放一个完整的人 —— 于是同一镜里出现两个同一个人（S06 的真实事故）。
       用 shot.faces 只喂“确实露脸”的角色参考图。
    """
    cast = shot.get("cast") or [shot.get("char")]
    # 同一角色可以按镜换装（现代 / 玄幻两套造型）：shot.outfits 优先于角色全局服装
    per_shot = shot.get("outfits") or {}
    parts = []
    for i, name in enumerate(cast, 1):
        c = chars.get(name) or {}
        outfit = ((per_shot.get(name) or "").strip()
                  or (c.get("outfit_en") or "").strip())
        who = (c.get("desc_en") or name).strip()
        if outfit:
            parts.append("%d) %s (%s), wearing exactly: %s" % (i, name, who, outfit))
        else:
            parts.append("%d) %s (%s)" % (i, name, who))
    # shot.extras：没有参考图的临时角色（客人、路人）。
    # 🔴 坑（实测 ep02 S06）：只写 prompt 说“四个角色”，但白名单句里只列了两只猫
    #    并声明“these are the only bodies visible”，模型就把客人全删了 —— 提示词自相矛盾，
    #    白名单那句赢了。所以额外角色必须也进白名单，人数也要算进 headcount。
    extras = shot.get("extras") or []
    extra_parts = []
    extra_count = 0
    for i, ex in enumerate(extras, 1):
        if isinstance(ex, dict):
            desc = (ex.get("desc") or "").strip()
            n = int(ex.get("count") or 1)
        else:
            desc = str(ex).strip()
            n = 1
        if not desc:
            continue
        extra_count += n
        extra_parts.append("%d) %s" % (len(parts) + i, desc))
    allbodies = parts + extra_parts
    # 🔴 户外/非线性场景（山谷、溪边）：默认那句 "The rest of the room keeps … furnishings"
    #    会把模型往室内带（没有墙也要造一面墙）。shot.set_clause 可整句替换。
    _set_clause = (shot.get("set_clause") or "").strip() or (
        "The rest of the room keeps exactly the same furnishings and lighting as the location plate.")
    return (" Headcount in this frame is exactly %d, and these are the only bodies visible: %s. "
            "%s "
            "Their outfits are fixed for the whole film and match the character reference exactly."
            % (len(parts) + extra_count, " ".join(allbodies), _set_clause))

def _human_cast_clause(shot, chars):
    """真人角色的**定性句**：明确「这些是人，不是兽」。

    🔴 坑（实测 ep05 S18）：世界观锚里有一句通用描述
       "a cartoon animal with a full furry animal head, a furry muzzle and snout…"
       —— 它描述的是这个世界里的**动物居民**，但当一镜里全是真人时（老乡夫妇），
       模型会把这句通用描述套到画面主体身上，把两位老乡画成狐狸脸/狗脸的兽脸。
       修法：真人角色逐个点名定性，把「人」和「兽」在提示词里彻底分开。
    """
    cast = shot.get("cast") or ([shot.get("char")] if shot.get("char") else [])
    humans = []
    for name in cast:
        c = (chars or {}).get(name) or {}
        d = (c.get("desc_en") or c.get("desc") or "").strip()
        if d and _is_human_character(d):
            humans.append((name, d))
    if not humans:
        return ""
    parts = []
    for name, d in humans:
        parts.append("%s (%s)" % (name, d))
    # 🔴 全真人项目（本片所有角色都是人类）：不要再套「部分角色是拟人动物」那套措辞。
    #    那套句子里有 "animal inhabitants of this world"、"NO fur / NO muzzle" 这类
    #    大量否定词——真人项目里它们只会把「动物」这个概念引进画面，反而招兽化
    #    （道医全真人片实测：每镜都被顶成兽形）。改用纯正向的人类定性。
    _all_names = [n for n in (shot.get("cast") or [shot.get("char")]) if n]
    _proj_all_human = bool(chars) and all(
        _is_human_character(((c or {}).get("desc_en") or (c or {}).get("desc") or ""))
        for c in chars.values() if c)
    if _proj_all_human and _all_names and len(humans) == len(_all_names):
        return (" Cast separation for this frame: %s. Every one of them is a real human being: "
                "a human face with human eyes, human nose and human lips, true-to-life human skin "
                "with natural pores and fine wrinkles, human hair, human ears, and human hands with "
                "human fingers. Photographed as real people in a live-action film."
                % "; ".join(parts))
    return (" Cast separation for this frame: %s. Each of them is a REAL HUMAN PERSON: "
            "a human face with human eyes, human nose and human lips, human skin with no fur "
            "anywhere on the head or body, human hair or a human headscarf, human ears, "
            "NO animal muzzle, NO snout, NO whiskers, NO fur, NO tail, NO animal ears, "
            "NO paws. Their visible hands are human hands with human fingers and human skin. "
            "Do not draw them as anthropomorphic animals and do not give them any animal "
            "feature whatsoever. The generic animal description that describes the animal "
            "inhabitants of this world applies only to the animal characters in this frame, "
            "never to these human people."
            % "; ".join(parts))


def _frame_for_shot(cfg, paths, shot, exe, chars=None, dry=False, chain_in=None, plan=False):
    """生成一镜首帧。

    chain_in：上一镜视频的尾帧截图路径（link="prev-ref" 专用）。
    它会被当成**最后一张参考图**，和已经收好的人脸图、道具图、场景板一起送进生图接口，
    重新生成本镜首帧——而不是像旧 link="prev" 那样把尾帧直接拷贝成首帧。
    """
    sid = shot["id"]
    out = os.path.join(paths["frames"], sid + ".jpg")
    fmode = (shot.get("frame") or {}).get("mode", "source")
    cname = shot.get("char") or "hero"
    cdir = char_dir(paths, cname)
    face_ref = os.path.join(cdir, "face_ref.jpg")
    source = os.path.join(cdir, "source.jpg")
    ratio = cfg["agnes"].get("aspect_ratio") or "9:16"

    if fmode == "plate":
        # 空镜（无人物）：直接用场景板裁切当首帧
        plate = plate_for(paths, shot, ignore_skip=True)
        if not plate:
            die("%s 的 frame.mode=plate 但没有场景板（先跑 scene-gen）" % sid)
        if plan or dry:
            if dry:
                info("%s 首帧预览：使用场景板 %s" % (sid, plate))
            return {"id": sid, "action": "plate", "source": plate}
        w, h = RATIO_SIZE.get(ratio, (720, 1280))
        if exe:
            ff_crop_to(w, h, plate, out, exe)
        else:
            shutil.copy2(plate, out)
        info("%s 首帧 = 场景板空镜（无人物）" % sid)
        return out

    if not os.path.exists(face_ref) and fmode != "gen":
        die("找不到角色 %s 的 face_ref.jpg，先运行 char-gen / char-add" % cname)

    if fmode == "source":
        if plan or dry:
            if not os.path.isfile(source):
                die("找不到角色 %s 的 source.jpg" % cname)
            if dry:
                info("%s 首帧预览：使用角色原图 %s" % (sid, source))
            return {"id": sid, "action": "source", "source": source}
        w, h = RATIO_SIZE.get(ratio, (720, 1280))
        if exe:
            ff_crop_to(w, h, source, out, exe)
            info("%s 首帧 = 角色原图裁切" % sid)
        else:
            shutil.copy2(source, out)
            info("%s 首帧 = 角色原图（未裁切）" % sid)
        return out

    prompt = (shot.get("frame") or {}).get("prompt")
    if not prompt:
        die("%s 的 frame.mode=%s 但没有 frame.prompt" % (sid, fmode))
    # 地域锁定锚放**最前面**：用户写的场景描述常常是 "An old city street corner" 这种
    # 中性说法，模型会按"东亚老街"的默认先验给出日式町屋。
    # 锚在开头才能压住这个先验（放结尾权重不够，实测照样出日式）。
    anchor_text = scene_anchor(cfg, paths, shot)
    prompt = anchor_text + " " + prompt
    # 空镜生成模式（gen）：没有人物，不需要锁脸、不需要人物白名单，
    # 但可以喂场景板当参考，用来生成「空镜 + 特定道具」的定制画面。
    is_empty_gen = (fmode == "gen")
    # 🔴 无脸极近景（no_faces）也不能加「锁脸 / 人物定性」句：写了
    #    「Keep the face … exactly as in the reference image」却又不喂人脸图，
    #    ep19 S07-S10 实测被顶成「猫半身站在厨房里」，特写全废。
    no_faces = bool(shot.get("no_faces"))
    if not is_empty_gen and not no_faces:
        if "identity drift" not in prompt.lower():
            prompt += FACE_LOCK
        # 🔴 旧守卫：提示词里已经写了 anthropomorphic animal / east asian 就别再叠加，
        #    否则「All characters are East Asian Chinese…」会把猫拉回人样长人类五官。
        if "east asian" not in prompt.lower() and "anthropomorphic animal" not in prompt.lower():
            prompt += character_type_clause(cfg, paths)
        # 🔴 真人保险（ep05 S18 事故修复）：这一镜里有真人时，必须加 ANTHROPOMORPHIC 句，
        #    它里面那句 "A character explicitly described as a human being is a real human…"
        #    是「真人邻居不被兽化」的唯一保险。
        #    注意：不能用 is_animal_project() 判断——不少项目（如 ep05）没在 project.json
        #    里写 character_type，但它确实是拟人动物项目；这里改用「这一镜有没有真人」
        #    来决定，且只在**确实缺这句**时才补，避免重复。
        # 🔴 2026-11-11 修：全真人镜不该再套「大部分角色是拟人动物」的世界观句。
        #    旧版只要 _human_cast_clause 非空就追加 ANTHROPOMORPHIC，于是全真人项目
        #    的提示词里同时出现「All characters are East Asian Chinese（人类）」和
        #    「Most characters are anthropomorphic animals（兽）」——两句直接打架。
        #    这句本来只为「人兽混居」的镜服务，全真人时用不上。
        _cast_here = shot.get("cast") or ([shot.get("char")] if shot.get("char") else [])
        _all_human = bool(_cast_here) and all(
            _is_human_character(str(((chars or {}).get(n) or {}).get("desc_en")
                                    or ((chars or {}).get(n) or {}).get("desc") or ""))
            for n in _cast_here)
        if (not is_empty_gen and chars and _human_cast_clause(shot, chars)
                and not _all_human
                and "keep the two kinds of character visually distinct" not in prompt.lower()):
            prompt += ANTHROPOMORPHIC
    # 参考图收集（**必须在人物白名单之前**——白名单那段的绑定声明要用到 ref_bind）
    # 🔴 shot.no_faces=true（极近景，不露脸）：不喂人脸参考图。
    #    没有脸要锁，喂了反而会把模型往「半身/全身人物照」上带，
    #    把「只露爪子的特写」顶成站立人物镜（实测 ep05 S06）。
    no_faces = bool(shot.get("no_faces"))
    face_cast = shot.get("faces") or shot.get("cast") or [cname]
    ang = (shot.get("angle") or "").strip()
    refs = []
    ref_bind = []          # [(角色名, 参考图路径)]，用于在提示词里绑定「哪张脸是谁」
    if not is_empty_gen and not no_faces:
        for n in face_cast:
            # 按机位取对应角度的参考图：侧面机位喂侧脸、背面机位喂背影，
            # 没裁出来或机位不明确就回落到 face_ref.jpg（最稳）。
            p = view_for_angle(paths, n, ang)
            if p and os.path.exists(p):
                refs.append(p)
                ref_bind.append((n, p))
        if not refs:
            refs = [face_ref]
            ref_bind.append((cname, face_ref))

    # 人物白名单 + 服装锁
    if not is_empty_gen and no_faces:
        # 极近景分支：只声明爪子/前臂入画，不追加人数白名单和两人站位。
        prompt += _paws_only_clause(shot, chars or {})
    elif not is_empty_gen:
        prompt += _cast_clause(shot, chars or {})
        prompt += _position_clause(shot)
        # 🔴 真人定性句（ep05 S18 事故修复）：画面里有真人时必须逐个点名，
        #    否则世界观锚里的通用动物描述会把真人画成兽脸。
        prompt += _human_cast_clause(shot, chars or {})
        # 🔴 双人同框时，模型会把两张脸"平均"——猫哥的海豹重点色深褐面罩
        #    被浅色脸的阿姨冲淡，出成白脸带褐斑（ep04 S05/S06 真实事故）。
        #    原因：喂了两张 face_ref，但提示词没说"哪张图对应画面里哪个人"。
        #    修法：显式绑定 + 重复每个角色的辨识特征 + 强调互不相同的配色。
        if len(ref_bind) >= 2:
            names = [n for n, _ in ref_bind]
            # 🔴 全真人项目里不能写 "fur colouring"：这个词会把画面往兽形带
            #    （道医全真人片实测）。真人版只说五官与肤色不混。
            _binding_all_human = bool(chars) and all(
                _is_human_character(((c or {}).get("desc_en") or (c or {}).get("desc") or ""))
                for c in chars.values() if c)
            _keeps = ("each character keeps its own exact face, its own skin tone and its own "
                      "eye colour, with no shared features between them."
                      if _binding_all_human else
                      "each character keeps its own exact face, its own fur colouring and its own "
                      "eye colour, with no shared markings between them.")
            prompt += (" Reference photo %d is the face of %s; reference photo %d is the face of %s. "
                       "Do not blend the two faces together and do not average their colouring — "
                       "%s"
                       % (1, names[0], 2, names[1], _keeps))
            for i, (n, _) in enumerate(ref_bind, 1):
                c = (chars or {}).get(n) or {}
                desc = (c.get("desc_en") or "").strip()
                if desc:
                    prompt += (" %s: %s" % (n, desc))
            # 动物角色的手必须是爪子，不能退回人类手（ep04 S23 真实事故）
            # 🔴 坑（实测 ep05 S18）：这句原本**无条件**追加，但画面里可能有真人
            #    （老乡夫妇）。「Every character's hands are paws」会和真人声明
            #    「human hands with human fingers」直接打架，模型两边各取一半，
            #    结果把祥婶和老乡画成了兽脸（真人邻居被兽化）。
            #    修法：按角色分开声明——动物说爪子，真人说人手；全是动物才用原句。
            prompt += _paws_clause(shot, chars or {})
    # 室内镜头不要飘到街上（模型很容易把“面馆”画成灯笼街）
    if (shot.get("scene") or {}).get("interior", True):
        # 注意：这里不能写死 "the shop"——公寓、卧室这种内景会被推成店铺。
        # 🔴 这里必须用**纯正向**描述：写 "no hanging lanterns" 这类否定句，
        #    等于把「灯笼」这个概念喂给模型，反而会招来日式圆灯笼（实测反复出现）。
        # 🔴 陈设一律取该场景自己的 `scene.set`，**不要在这里硬写**。
        #    之前硬写了「刷金属吊灯 + 白墙纸条」，套到菜市场/后厨上就成了串味
        #    （ep04 菜市场首帧里冒出来米面馆的吊灯和手写纸条）。
        sc = shot.get("scene") or {}
        where = (sc.get("place") or "").strip() or "this interior"
        detail = ""
        st = sc.get("set") or []
        # 🔴 2026-11-09：首帧已经带 Staging 的 PLACE / DRESSING 锁时，不再把
        #    scene.set 整份清单拼成 "Visible in this interior …"。两份陈设清单
        #    会打架，而且 set 里的「木凳 / 面碗」会被模型当成必须有、照着画
        #    （ep19 双人镜坐下、店里冒面条的元凶之一）。
        has_staging = "Staging is fixed for the whole film" in prompt
        if st and not has_staging:
            detail = (" Visible in this interior, from the location's own furnishings: "
                      + "; ".join(str(x).rstrip(".") for x in st[:8]) + ".")
        # 🔴 纯正向：写「no street outside」等于把「街道」喂给模型，反而招来外景
        #    （ep19 S04 实测跑到户外花园）。只说「这间屋子里有什么」。
        prompt += (" This frame is set entirely inside %s. Every visible wall, furnishing, prop "
                   "and light source belongs to this one room and stays the same throughout.%s"
                   % (where, detail))

    # 🔴 声画契约（v2.0.0）：明确这一镜是「静音画面 / 对白 / 旁白」。
    #    空镜被念、该说话时不说，根因都是提示词只有画面描述、没有配音声明。
    # 🔴 2026-11-13：首帧是**静态图**，不需要声画契约。加上「moves their lips and jaw in
    #    precise lip-sync with the spoken line」这种句子，模型会自己把"the spoken line"
    #    编成画面上的字幕文字（ep22 S27 实测：首帧顶部渲染出一段英文乱码）。
    #    shot.frame_no_voice=true 时跳过（只影响首帧链，视频链照旧要契约）。
    if not shot.get("frame_no_voice"):
        prompt += _voice_clause(shot)
    # 外置画风 / 运镜（项目根目录的 style.md、camera.md），有就拼上
    prompt += _load_style_block(paths)

    # shot.faces / 参考图收集：已在上面（人物白名单之前）完成，
    # 因为白名单里的「哪张脸是谁」绑定声明要用到 ref_bind。

    # 🔴 道具参考图（shot.props）：菜品/食材类镜头必须喂。
    #   文字描述再准，模型也画不准中国地方菜（鲊广椒这种金黄颗粒裹红辣椒的东西，
    #   纯靠文字会画成一堆鲜辣椒或深红褐色膏体）。一张真实参考图顶十句描述。
    prop_refs = []
    for pn in (shot.get("props") or []):
        pp = os.path.join(paths["props"], str(pn) + ".jpg")
        if os.path.exists(pp):
            prop_refs.append((str(pn), pp))
    if prop_refs:
        for pn, pp in prop_refs:
            refs.append(pp)
        # 🔴 编号要接着人脸图往后数，不能从 1 开始——
        #    人脸绑定声明已经用了「Reference photo 1 / 2」，重复编号会让模型混乱。
        base = len(ref_bind)
        prop_bits = []
        for i, (pn, _) in enumerate(prop_refs):
            bit = ("Reference photo %d is a close-up of %s itself — the actual food, correctly "
                   "coloured and correctly textured. Reproduce its exact colour and texture in "
                   "this frame." % (base + i + 1, pn))
            lock = _prop_shape_lock(paths, pn)
            if lock:
                bit += " " + lock
            prop_bits.append(bit)
        prompt += " " + " ".join(prop_bits)

    # 🔴 只锁形态、不喂图（shot.shape_props）
    #    ep07 事故：食物特写参考图 + 长形态锁定句，会把人物整体压掉 ——
    #    S02（猫哥端锅）、S05（狼兄凑近砂锅）出图里一个人都没有，台词全成了画外音。
    #    所以分成两档：
    #      props       = 喂参考图 + 加锁定句（只给「纯食物镜」用）
    #      shape_props = 只加锁定句，不喂图（「有人物的镜」用，保证人画得出来）
    for pn in (shot.get("shape_props") or []):
        lock = _prop_shape_lock(paths, str(pn))
        if lock:
            prompt += " " + lock

    # 🔴 微表情进首帧（2026-11-12）：
    #    micro 以前只写进剧本 md（`**微表情**：...`），**从来没进过任何提示词**，
    #    模型收到的只有 action + 台词。这就是「人物没有微表情、一眼 AI」的根因：
    #    首帧的脸永远是「标准皱眉/标准微笑」，视频只能在这个标准表情上演。
    #    优先读 shot.micro_en（手写英文，最准），没有就把中文 micro 直接附上兜底。
    _me = (shot.get("micro_en") or "").strip()
    if _me:
        prompt += (" At this exact frame the face and body carry this micro-expression: " + _me)
    elif (shot.get("micro") or "").strip():
        prompt += (" Micro-expression at this frame (keep it subtle and physical, never a posed "
                   "expression): " + (shot.get("micro") or "").strip())

    # shot.no_plate / plate_mode="none"：极近景不给场景板。
    # plate_mode="crop"：只给裁掉家具的上半幅板（见 plate_for / scene-crop）。
    plate = plate_for(paths, shot)
    if plate:
        refs.append(plate)
        mode = (shot.get("plate_mode") or "").strip().lower()
        if mode == "crop":
            # 🔴 裁板只提供「还是同一家店」的墙、灯笼、菜单牌和光。
            #    绝不能再说「furniture / set dressing / props 全部照抄」——
            #    那正是模型把凳子、面碗、门口街景搬进首帧的指令（ep19 实证）。
            prompt += (" The reference location plate shows this same room's walls, ceiling "
                       "lanterns, wall hangings and warm lighting. Keep those walls, lanterns "
                       "and light exactly as in the plate. The furniture, table top and props "
                       "in this frame come only from the description above. "
                       "Keep every character exactly as in the character references.")
        elif is_empty_gen:
            _plate_clause_gen = (shot.get("plate_clause") or "").strip() or (
                "The location is identical to the reference location plate: same walls, counter, "
                "furniture, set dressing, props and lighting; only the camera position and framing "
                "change.")
            prompt += (" " + _plate_clause_gen +
                       " The plate shows the empty location, and the specific objects named above "
                       "are now present in it.")
        else:
            # 🔴 户外场景（山谷/溪边/田野）：默认那句 "same walls, counter, furniture"
            #    会让模型在空地上造出墙和柜台。shot.plate_clause 可整句替换成地形/植被版。
            _plate_clause = (shot.get("plate_clause") or "").strip() or (
                "The location is identical to the reference location plate: same walls, counter, "
                "furniture, set dressing, props and lighting; only the camera position and framing "
                "change.")
            prompt += (" " + _plate_clause +
                       " Keep every character exactly as in the character references.")
    else:
        if shot.get("no_plate") or (shot.get("plate_mode") or "").strip().lower() == "none":
            info("%s 按 no_plate/plate_mode=none 跳过场景板（极近景，避免照抄中景构图）" % sid)
        else:
            warn("%s 没有场景板（先跑 scene-gen），首帧只锁人物" % sid)

    # 🔴 link="prev-ref"：尾帧作为最后一张参考图，与角色脸 / 道具 / 场景板一起重新出图。
    #    放在 refs 末尾有两个好处：① 前面「Reference photo 1/2 是谁」的绑定编号不用改；
    #    ② 身份与场景锚排在前面、权重更稳，尾帧只负责接续动作和物件位置。
    #    绝不能把尾帧插到第 1 位——那会让人脸绑定和道具编号全部错位（ep04 事故同类）。
    if chain_in and os.path.exists(chain_in):
        refs.append(chain_in)
        prompt += CHAIN_CONTINUITY % len(refs)
        info("%s 多图接力：尾帧 + 人脸 + 场景板，共 %d 张参考图" % (sid, len(refs)))
    elif chain_in:
        warn("%s 的尾帧参考图不存在（%s），退回普通多参考图出首帧" % (sid, chain_in))

    if plan:
        return {"id": sid, "action": "generate", "prompt": prompt,
                "references": refs, "aspect_ratio": ratio}

    if dry:
        print("\n===== %s 首帧最终提示词（%d 字）=====" % (sid, len(prompt)))
        print(prompt)
        print("----- 参考图 %d 张 -----" % len(refs))
        for i, r in enumerate(refs, 1):
            print("  %d. %s" % (i, r))
        return None

    require_agnes_creds(cfg)
    n_face = len([r for r in refs
                  if os.path.basename(r) == "face_ref.jpg"
                  or os.path.basename(os.path.dirname(r)) == "views"])
    # 机位决定了喂哪张角度图，日志要能看出来
    used_view = ""
    for r in refs:
        if os.path.basename(os.path.dirname(r)) == "views":
            used_view = os.path.splitext(os.path.basename(r))[0]
            break
    info("%s 生成首帧（机位 %s，参考图 %d 张：人脸 %d%s + 场景 %d）"
         % (sid, shot.get("angle") or "wide", len(refs), n_face,
            ("/" + used_view) if used_view else "", 1 if plate else 0))
    raw, _ = agnes_image_generate(cfg, prompt, ref_paths=refs, project_paths=paths)
    save_image_bytes(raw, out, exe)
    info("%s 首帧 -> frames/%s.jpg" % (sid, sid))
    return out


def do_frames(cfg, paths, only=None, force=False, dry=False, plan=False, tail_reference=None):
    exe = None if plan or dry else have_ffmpeg(cfg)
    if not exe and not (plan or dry):
        warn("未找到 ffmpeg：首帧不做裁切；assemble 阶段仍需要 ffmpeg")
    story = load_json(paths["shots"])
    shots = story["shots"]
    if not shots:
        die("script/shots.json 里没有镜头")
    chars = {c.get("name"): c for c in (story.get("characters") or [])}
    only_set = set(only.split(",")) if only else None
    queue = []
    planned = []
    for i, shot in enumerate(shots):
        if only_set and shot["id"] not in only_set:
            continue
        if shot.get("reuse"):
            # 回忆镜头直接用旧集片段剪（见 recall 命令），不需要首帧
            continue
        target = os.path.join(paths["frames"], shot["id"] + ".jpg")
        if os.path.exists(target) and not force:
            info("%s 跳过：首帧已存在（--force 覆盖）" % shot["id"])
            continue
        link = (shot.get("link") or "").strip().lower()
        if link in ("prev", "tail", "prev-tail", "prev_tail"):
            prev_clip = os.path.join(paths["clips"], shots[i - 1]["id"] + ".mp4") if i > 0 else ""
            if plan or dry:
                if dry:
                    info("%s 首帧预览：使用上一镜视频尾帧" % shot["id"])
                if plan:
                    planned.append({"id": shot["id"], "action": "tail", "previous_clip": prev_clip})
                continue
            if prev_clip and os.path.exists(prev_clip) and exe:
                extract_tail_frame(prev_clip, target, exe)
                info("%s 首帧 = %s 尾帧（接力）" % (shot["id"], os.path.basename(prev_clip)))
                continue
            info("%s 接力镜头：上一镜还没出片，等视频阶段自动取尾帧" % shot["id"])
            continue
        if link == LINK_REF_WORD and not plan:
            # 先按常规多参考图出一张「官方首帧」（也是 tail_frame 的落点、接力失败时的兜底）。
            # 视频提交前会用上一镜尾帧再叠一张参考图重出一次，见 _regen_frame_from_tail。
            info("%s 先出常规首帧；视频阶段会用上一镜尾帧 + 角色脸 + 场景板重新接力出图"
                 % shot["id"])
        if plan:
            if tail_reference and link != LINK_REF_WORD:
                die("--tail-reference 仅用于 link=prev-ref 的镜头")
            planned.append(_frame_for_shot(cfg, paths, shot, exe, chars,
                                          chain_in=tail_reference, plan=True))
        else:
            queue.append(shot)

    if plan:
        return planned

    # 🔴 并发首帧（2026-11-12）：串行实测 10 分钟一张，20 张首帧要三个多小时。
    #    首帧出图是纯函数（读参考图 → 出一张 → 落盘），没有跨镜状态，可以直接并发。
    #    并发数同样走 `agnes.image_jobs`（默认 3）。
    if not queue:
        return
    if dry:
        for sh in queue:
            _frame_for_shot(cfg, paths, sh, exe, chars, dry=True)
        return
    jobs = int((cfg.get("agnes") or {}).get("image_jobs") or 3)
    from concurrent.futures import ThreadPoolExecutor, as_completed

    def _one(sh):
        _frame_for_shot(cfg, paths, sh, exe, chars)
        return sh["id"]

    if jobs <= 1:
        for sh in queue:
            try:
                info("首帧完成 %s" % _one(sh))
            except BaseException as e:
                warn("%s 首帧失败：%s" % (sh["id"], e))
    else:
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            futs = {pool.submit(_one, sh): sh for sh in queue}
            for f in as_completed(futs):
                sh = futs[f]
                try:
                    info("首帧完成 %s" % f.result())
                except BaseException as e:
                    warn("%s 首帧失败：%s" % (sh["id"], e))


def cmd_frame(args):
    cfg, paths = load_project(args.dir)
    tail_reference = args.tail_reference
    if tail_reference:
        if not args.plan or not args.only or "," in args.only:
            die("--tail-reference 需要 --plan 与单镜 --only")
        tail_reference = os.path.abspath(tail_reference)
        if not os.path.isfile(tail_reference):
            die("找不到尾帧参考图：" + tail_reference)
    if args.plan:
        plan = do_frames(cfg, paths, args.only, args.force, plan=True, tail_reference=tail_reference)
        if tail_reference and (len(plan) != 1 or plan[0]["action"] != "generate"):
            die("没有待生成的 prev-ref 镜头；已有首帧时加 --force")
        save_json(args.plan, plan)
    else:
        do_frames(cfg, paths, args.only, args.force, dry=args.dry_run)


def cmd_frame_import(args):
    cfg, paths = load_project(args.dir)
    sid = args.shot
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", sid):
        die("无效的镜头 ID：" + sid)
    story = load_json(paths["shots"])
    if not any(s.get("id") == sid and not s.get("reuse") for s in story["shots"]):
        die("找不到可导入首帧的镜头：" + sid)
    source = os.path.abspath(args.image)
    if not os.path.isfile(source):
        die("找不到首帧图片：" + source)
    target = os.path.join(paths["frames"], sid + ".jpg")
    if os.path.exists(target) and not args.force:
        die("首帧已存在，如需覆盖请加 --force：" + target)
    exe = have_ffmpeg(cfg)
    if not exe:
        die("导入首帧需要 ffmpeg，请配置其路径或安装 imageio-ffmpeg")
    w, h = RATIO_SIZE.get(cfg["agnes"].get("aspect_ratio"), (720, 1280))
    os.makedirs(paths["frames"], exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=paths["frames"], prefix=".frame_", suffix=".jpg")
    os.close(fd)
    try:
        ff_crop_to(w, h, source, tmp, exe, single_frame=True)
        if not os.path.getsize(tmp):
            die("图片未能解码：" + source)
        if args.force:
            os.replace(tmp, target)
        else:
            try:
                os.link(tmp, target)
            except FileExistsError:
                die("首帧已存在，如需覆盖请加 --force：" + target)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    info("%s 首帧 -> %s" % (sid, target))


# ----------------------------------------------------------------------------- video

def _clamp_seconds(v, cap=12):
    """把镜头时长夹到接口允许的范围。cap=12 是 Agnes 的上限；
    Seedance 2.5（Ark）单次最长 30 秒，调用方按通道传 cap=30。"""
    try:
        v = int(round(float(v)))
    except Exception:
        v = 8
    return max(4, min(cap, v))


def _cfg_is_ark(cfg):
    """本项目的默认视频通道是不是 Ark（火山方舟 Seedance）。
    用于决定单镜时长上限：Ark 30 秒、Agnes 12 秒。
    判定依据与配置面板里 _sec_cap 保持一致：端点含 ark，或模型名是 ep-/cgt- 接入点。"""
    v = (cfg.get("video") or {})
    if "ark" in str(v.get("endpoint") or "").lower():
        return True
    if str(v.get("model") or "").strip().startswith(("ep-", "cgt-")):
        return True
    return False


def extract_tail_frame(clip, dst, exe, back=0.4):
    """取上一段视频的最后一帧，作为下一段的首帧（接力拍摄）。"""
    ff_run(exe, ["-y", "-loglevel", "error", "-sseof", "-%.2f" % back, "-i", clip,
                 "-frames:v", "1", "-q:v", "2", dst])


def _regen_frame_from_tail(cfg, task, chain_in, exe):
    """link="prev-ref"：用「上一镜尾帧 + 角色脸 + 场景板」重新生成本镜首帧。

    在视频提交前调用（此时上一镜的 clip 已存在，尾帧抽得出来）。
    生成的图直接写回 frames/<sid>.jpg，成为这一镜正式的首帧/视频入点；
    接力前的那张普通首帧备份到 frames/_chain/<sid>_base.jpg，方便对照和回退。
    """
    root = task.get("proj_dir")
    if not root:
        warn("%s 缺少 proj_dir，无法做多图接力，退回普通首帧" % task["shot"])
        return False
    try:
        cfg2, paths2 = load_project(root)
        story2 = load_json(paths2["shots"]) or {}
        shot2 = next((s for s in (story2.get("shots") or [])
                      if s.get("id") == task["shot"]), None)
        if not shot2:
            warn("%s 在镜头表里找不到，退回普通首帧" % task["shot"])
            return False
        chars2 = {c.get("name"): c for c in (story2.get("characters") or [])}
        chain_dir = os.path.join(paths2["frames"], "_chain")
        os.makedirs(chain_dir, exist_ok=True)
        base = task["frame"]
        if os.path.exists(base):
            shutil.copy2(base, os.path.join(chain_dir, task["shot"] + "_base.jpg"))
        _frame_for_shot(cfg2, paths2, shot2, exe, chars2, chain_in=chain_in)
        return os.path.exists(base)
    except Exception as e:
        warn("%s 多图接力出首帧失败（%s），退回普通首帧" % (task["shot"], e))
        return False


def _submit_one(cfg, task, force_tier=None, force_max_attempts=None):
    a = cfg["agnes"]
    sid = task["shot"]
    prev = task.get("link_prev")
    first = None
    if prev and os.path.exists(prev):
        exe = have_ffmpeg(cfg)
        if exe:
            # 🔴 接力帧必须抽到 **frames/_chain/** 下，绝不覆盖 frames/<sid>.jpg。
            #    （2026-10-25 修：旧代码直接写 task["frame"]，把 skill 生成的原始首帧
            #     覆盖成了接力帧——audit 对不上、frame --only 重出后视频却是旧接力帧、
            #     --force 重提时再被覆盖一次，资产纯净性被破坏。）
            #    原首帧是「这一镜的官方构图」，接力帧只是「这一镜的入点」，
            #    两者用途不同，都要留。
            chain_dir = os.path.join(os.path.dirname(task["frame"]), "_chain")
            os.makedirs(chain_dir, exist_ok=True)
            chain_in = os.path.join(chain_dir, sid + "_in.jpg")
            extract_tail_frame(prev, chain_in, exe)
            if task.get("chain_ref") and _regen_frame_from_tail(cfg, task, chain_in, exe):
                # 多图接力：新首帧已写回 frames/<sid>.jpg，视频直接用它。
                # 身份锚（face_ref）和场景锚（场景板）在这一次出图里始终在场，
                # 所以不像裸尾帧接力那样一镜一镜往下漂。
                first = frame_source(cfg, task["frame"])
                info("%s 多图接力完成：尾帧 + 角色脸 + 场景板重新生成首帧" % sid)
            else:
                first = frame_source(cfg, chain_in)
                info("%s 首帧 = %s 的尾帧（接力，不重新构图；原首帧保留在 frames/%s.jpg）"
                     % (sid, os.path.basename(prev), sid))
    if first is None:
        first = frame_source(cfg, task["frame"])
    last = None
    if task.get("tail"):
        last = frame_source(cfg, task["tail"])
        info("%s 尾帧 = %s（落点钉在下一镜的构图上）" % (sid, os.path.basename(task["tail"])))
    if force_tier is not None:
        tiers = video_tier_list(cfg)
        tn = tiers[force_tier]["name"] if 0 <= force_tier < len(tiers) else "?"
        is_ark = _tier_is_ark(tiers[force_tier]) if 0 <= force_tier < len(tiers) else False
        # 🔴 Seedance 2.5 单次最长 30s；_clamp_seconds 目前把 12s 之上也压下来了，
        # 走 Ark 时允许到 30s。
        sec = task["seconds"]
        if is_ark:
            sec = max(4, min(30, int(sec)))
        tag = "Ark" if is_ark else "Agnes"
        info("%s 提交 %s（%ss, %s, %s）→ %s ..."
             % (sid, tag, sec, a.get("aspect_ratio", "9:16"), _vsz_label(a), tn))
    else:
        tag = "Ark" if _cfg_is_ark(cfg) else "Agnes"
        info("%s 提交 %s（%ss, %s, %s）..."
             % (sid, tag, task["seconds"], a.get("aspect_ratio", "9:16"), _vsz_label(a)))
    d = agnes_video_submit(cfg, task["prompt"], task["seconds"],
                           a.get("aspect_ratio", "9:16"),
                           first_frame=first, last_frame=last, seed=task.get("seed"),
                           force_tier=force_tier, force_max_attempts=force_max_attempts)
    vid = d.get("video_id") or d.get("id")
    info("%s 已入队 video_id=%s" % (sid, vid))
    return {"shot": sid, "video_id": vid, "seconds": task["seconds"],
            "clip": task["clip"], "status": "queued", "progress": None,
            "tier": d.get("_tier")}


def do_videos(cfg, paths, only=None, force=False, wait=False, allow_partial=False,
              prepared_frames=False):
    require_video_agnes_creds(cfg)
    a = cfg["agnes"]
    story = load_json(paths["shots"])
    shots = story["shots"]
    if not shots:
        die("script/shots.json 里没有镜头")
    # 真人锁定要用：判断这一镜里哪些角色是「人」，视频提示词据此声明。
    chars = {c.get("name"): c for c in (story.get("characters") or [])}
    only_set = set(only.split(",")) if only else None

    tasks = []
    for idx, shot in enumerate(shots):
        if only_set and shot["id"] not in only_set:
            continue
        if shot.get("reuse"):
            continue
        sid = shot["id"]
        frame_path = os.path.join(paths["frames"], sid + ".jpg")
        link_now = (shot.get("link") or "").strip().lower()
        linked = link_now in ("prev", "tail", "prev-tail", "prev_tail") and idx > 0
        if not os.path.exists(frame_path) and not linked:
            info("%s 跳过：没有首帧图（先跑 frame）" % sid)
            continue
        clip_path = os.path.join(paths["clips"], sid + ".mp4")
        if os.path.exists(clip_path) and not force:
            info("%s 跳过：clips/%s.mp4 已存在（--force 覆盖）" % (sid, sid))
            continue
        prompt = (shot.get("video_prompt") or "").strip()
        if not prompt:
            die("%s 缺 video_prompt" % sid)
        # 🔴 微表情进视频提示词（2026-11-12）：同首帧，micro 以前从没到过模型手里。
        #    视频链是另一条独立生成链，光首帧有表情不够——运动中它会退回「标准表情」。
        #    追加一句「按这个顺序演」，把微表情写成时间序列而不是形容词。
        _me = (shot.get("micro_en") or "").strip()
        if _me:
            prompt += (" Throughout the shot the performance follows this order of small movements, "
                       "subtle and physical: " + _me)
        elif (shot.get("micro") or "").strip():
            prompt += (" Subtle micro-expression process during the shot: "
                       + (shot.get("micro") or "").strip())
        # 🔴 视频提示词也要锁真人（ep05 S18 事故）：
        #    首帧画对了不代表视频里不会被兽化——视频模型是另一条独立生成链，
        #    它只看到首帧图 + 文字，文字不写「这是人」，它就按世界观里的动物套。
        #    所以镜头里有真人时，视频提示词必须再声明一次。
        if chars and _human_cast_clause(shot, chars):
            prompt += " " + _human_cast_clause(shot, chars)
        # 🔴 声画契约（v2.0.0）：视频是配音的载体，比首帧更需要这一句。
        #    空镜被念、该说话时不说，根因都是这里没写清。
        prompt += _voice_clause(shot)
        # 🔴🔴 台词原文必须进视频提示词（2026-11-12《黄精》实测事故）：
        #    以前这里只说「这一镜有对白、要对口型」，**一个字台词都没给**，
        #    模型就自己按场景主题编词——整条片 30 镜，字幕一转录全是它瞎编的
        #    「这根药根怎么这样皱」之类，和剧本完全对不上，而且镜头之间互不相干。
        #    Agnes 是能念中文的，前提是台词原文就在 prompt 里。
        _ls = shot_lines(shot)
        if _ls:
            _quoted = " / ".join('"%s"' % x.strip() for x in _ls)
            prompt += (" The speaking character says this exact Mandarin line, word for word, with "
                       "natural Mandarin mouth shapes and no improvised or additional words: "
                       + _quoted)
        # 🔴 视频提示词也要锁爪子（ep06 S14/S16 事故）：
        #    首帧写了「furry animal paws」不代表视频里手还是爪子。
        #    视频链只吃「首帧图 + 文字」，文字不提手，模型在运动里就把毛爪画成
        #    白皮肤的人手（S16 甚至画出了做美甲的人手）。
        #    以前只在首帧链路追加 _paws_clause，视频链路漏了 —— 这里补齐。
        if chars:
            paw = _paws_clause(shot, chars)
            if paw:
                prompt += " " + paw.strip()
        # 🔴 极近景不露脸（ep05 S06）：视频模型容易在运动中把人「带进画」——
        #    首帧只有爪子，运镜一推就可能拉出半张脸。
        #    视频提示词也要钉死「全程不露脸」。
        if shot.get("no_faces"):
            # 🔴 2026-11-13《黄元王》火山长镜头：全真人项目不能写 paws。
            #    这句原来是无条件硬编码，真人手部特写会被画成毛爪。
            #    只有明确声明 character_type=human 的项目走人手版，
            #    其余（含没配该字段的拟人动物老项目）行为完全不变。
            if (cfg.get("character_type") or "").strip().lower() == "human":
                prompt += (" The camera stays in an extreme close-up on human hands and the "
                           "object for the whole shot. No face, no head and no body ever "
                           "enters the frame; the hands stay cropped at the wrist.")
            else:
                prompt += (" The camera stays in an extreme close-up on the paws, the soil and the plants "
                           "for the whole shot. No face, no head and no body ever enters the frame; "
                           "the subjects stay cropped at the wrist and the elbow throughout.")
        # 🔴 道具形态锁定也要进视频提示词（ep06 事故）：
        #    首帧画对了不代表视频里不跑偏——视频模型同样只看到首帧 + 文字，
        #    文字里不提形态，它在运动中就会把天麻「演化」成玉米棒/萝卜。
        for pn in (shot.get("props") or []):
            lock = _prop_shape_lock(paths, str(pn))
            if lock:
                prompt += " " + lock
        for pn in (shot.get("shape_props") or []):
            lock = _prop_shape_lock(paths, str(pn))
            if lock:
                prompt += " " + lock
        link = (shot.get("link") or "").strip().lower()
        chain_ref = (link == LINK_REF_WORD and not prepared_frames)
        prev_clip = None
        # prev-ref 也要串行等上一镜出片：尾帧是它的第一张输入图。
        if (link in ("prev", "tail", "prev-tail", "prev_tail") or chain_ref) and idx > 0:
            prev_clip = os.path.join(paths["clips"], shots[idx - 1]["id"] + ".mp4")

        # 尾帧桥接：把"下一镜的首帧"钉成本镜的落点。
        # 好处是剪辑点上 A 的最后一帧 == B 的第一帧，拼接处零跳变；
        # 而且每镜两端都锚在已生成的首帧上，不像"尾帧接力"那样一镜一镜往下漂。
        tail_spec = shot.get("tail_frame")
        tail_path = None
        if tail_spec:
            key = str(tail_spec).strip().lower()
            if key == "next":
                if idx + 1 < len(shots):
                    tail_path = os.path.join(paths["frames"], shots[idx + 1]["id"] + ".jpg")
                    key = shots[idx + 1]["id"]
            elif key not in ("", "false", "none"):
                tail_path = os.path.join(paths["frames"], str(tail_spec).strip() + ".jpg")
            if tail_path and not os.path.exists(tail_path):
                warn("%s 的尾帧 %s 还没生成（tail_frame=%s），本次不挂尾帧"
                     % (sid, os.path.basename(tail_path), tail_spec))
                tail_path = None
        tasks.append({
            "shot": sid,
            "link_prev": prev_clip,
            "tail": tail_path,
            "frame": frame_path,
            "clip": clip_path,
            "prompt": prompt,
            "seconds": _clamp_seconds(shot.get("duration") or a.get("seconds", 8),
                                     30 if _cfg_is_ark(cfg) else 12),
            "seed": shot.get("seed"),
            # 多图接力：提交前用上一镜尾帧 + 角色脸 + 场景板重新出本镜首帧。
            # 只有字符/布尔值，可以安全落进 _pending.json。
            "chain_ref": chain_ref,
            "proj_dir": paths["root"] if chain_ref else "",
        })

    if not tasks:
        info("没有需要提交的镜头")
        return []
    if not wait:
        slots = video_jobs(cfg)
        jobs = []
        runnable = [t for t in tasks if not t.get("link_prev") or os.path.exists(t["link_prev"])]

        def _persist():
            # 必须跟已有的 _pending.json 合并（分几批 --only 提交时直接覆盖会丢前一批）。
            # 🔴 合并时必须按 shot 去重：旧代码把 tasks 全量塞进 queue，没跟已有的
            #    keep_queue 比对，于是每跑一次 `video <dir>` 就整批追加一遍。
            #    fetch/driver 反复补提 → 同一镜被提交多次、各扣一次钱。
            #    本集实测队列被灌到 172 条，对账多烧 $11（2026-11-13）。
            done_ids = {j["shot"] for j in jobs}
            pend_path = os.path.join(paths["clips"], "_pending.json")
            old = load_json(pend_path, {}) or {}

            keep_jobs = []
            seen = set(done_ids)
            for j in (old.get("jobs") or []):
                sid = j.get("shot")
                if j.get("status") == "completed" or sid in seen:
                    continue
                seen.add(sid)
                keep_jobs.append(j)

            keep_queue = []
            for t in (old.get("queue") or []):
                sid = t.get("shot")
                if sid in seen:
                    continue
                seen.add(sid)
                keep_queue.append(t)

            for t in tasks:
                sid = t.get("shot")
                if sid in seen:
                    continue
                seen.add(sid)
                keep_queue.append(t)

            save_json(pend_path, {"jobs": keep_jobs + jobs, "queue": keep_queue})
            return len(jobs)

        cur = None
        try:
            for t in runnable[:slots]:
                cur = t
                jobs.append(_submit_one(cfg, t))
        except PaidTierNeedsConfirm as e:
            # 🔴 部分提交成功时必须先把已入队的 video_id 落盘再退出，
            #    否则服务器上任务照跑，本地却永远下载不到（ep21 实测丢 3 镜）。
            n = _persist()
            info("部分提交成功 %d 个，已写入 _pending.json，可用 fetch 续查" % n)
            die(str(e))
        except SubmitUncertain as e:
            # 结果未知的镜头不写回 queue（否则下一次 fetch 又提一遍 = 双倍扣费）
            n = _persist()
            _mark_uncertain(paths, cur or {}, str(e))
            info("部分提交成功 %d 个，已写入 _pending.json" % n)
            die("提交结果未知：%s\n"
                "  已记录到 clips/_uncertain.json。先去后台确认有没有这个任务，"
                "**确认没有再补提**（直接重提会重复扣费）。" % str(e)[:300])
        except SubmitError as e:
            n = _persist()
            info("部分提交成功 %d 个，已写入 _pending.json，可用 fetch 续查" % n)
            die("Agnes 队列已满，提交失败：%s。稍后重跑，或用 --wait 让脚本排队等待" % str(e)[:200])
        n = _persist()
        info("已提交 %d 个任务（并发上限 %d），其余 %d 个待补位。用 fetch 继续"
             % (n, slots, len(tasks) - n))
        return jobs

    solved = _run_scheduler(cfg, paths, [], tasks)
    bad = [j for j in solved if j.get("status") == "failed"]
    if bad and not allow_partial:
        sys.exit(2)
    if bad:
        warn("有 %d 个镜头没排上队，先合成已有片段（可之后单独补跑这些镜）" % len(bad))
    return solved


def _mark_uncertain(paths, task, reason):
    """把「提交超时、结果未知」的镜头记到 clips/_uncertain.json，等人工核对。

    这里不做任何自动重提：POST 已经发出去了，服务端可能已经建了任务。
    再提一次就是两份钱。留个记录，人看一眼后台就知道要不要补。
    """
    p = os.path.join(paths["clips"], "_uncertain.json")
    old = load_json(p, {}) or {}
    items = [x for x in (old.get("items") or []) if x.get("shot") != task.get("shot")]
    items.append({"shot": task.get("shot"), "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                  "seconds": task.get("seconds"), "reason": reason})
    save_json(p, {"items": items, "hint": "去后台确认这些镜头是否已有任务；确认没有再用 --only 单镜补提"})


def _run_scheduler(cfg, paths, jobs, queue):
    """Agnes 并发调度：最多 jobs 路同时生成，全局每 poll_interval 秒只查一个任务。"""
    a = cfg["agnes"]
    slots = video_jobs(cfg)
    interval = video_poll(cfg)
    deadline = time.time() + float(a.get("timeout", 7200))
    inflight = [j for j in (jobs or []) if j.get("status") != "completed"]
    queue = list(queue or [])
    finished = [j for j in (jobs or []) if j.get("status") == "completed"]
    last_poll = 0.0
    next_fill = 0.0
    rounds = max(1, int(a.get("submit_rounds", 10)))

    # ---- 分档并行配额 ----
    # video.tier_slots = {"0": 3, "2": 3}  表示第 1 档（免费）开 3 路、第 3 档（付费）再开 3 路，
    # 两组同时跑，总并发 = 各档配额之和。空缺或没配就退回全局 slots。
    vcfg = cfg.get("video") or {}
    tier_slots = vcfg.get("tier_slots") or {}
    use_quota = bool(tier_slots) and bool(vcfg.get("paid_requires_confirm") is False)
    # 每档当前占用的槽位数
    tier_used = {}
    # 档位轮转指针：分档配额模式下从哪一档开始试
    tier_rr = 0
    # 各档限流冷却：某档 429 后，冷却期内不再投喂它（速率限制要等窗口恢复）
    tier_cooldown = {}

    def _tier_ready(idx, now):
        until = tier_cooldown.get(idx)
        return not (until and now < until)

    def _tier_cap(idx):
        """这一档能占几个槽位；没配就返回 0（表示不参与配额）。"""
        for k, v in tier_slots.items():
            if int(k) == int(idx):
                return max(0, int(v))
        return 0

    def _pick_task_for_tier(idx):
        """给指定档位挑一个还没分配过档位的任务。"""
        for t in queue:
            if t.get("assigned_tier") is None:
                if t.get("link_prev") and not os.path.exists(t["link_prev"]):
                    continue
                t["assigned_tier"] = int(idx)
                return t
        return None

    while inflight or queue:
        # 补位：有空槽就提交下一个；队列满时等一会儿重新排队，不丢任务
        if queue and len(inflight) < slots:
            wait = next_fill - time.time()
            if wait > 0:
                time.sleep(min(wait, max(0.0, deadline - time.time())))
            while queue and len(inflight) < slots:
                runnable = [t for t in queue if not t.get("link_prev") or os.path.exists(t["link_prev"])]
                if not runnable:
                    break

                # ---- 分档配额模式：按各档配额分别投喂 ----
                if use_quota:
                    # 从上次成功的档开始试；失败时不推进指针，下一轮自然换到另一档，
                    # 避免总是先撞同一个限流档（限流是速率问题，不是队列满）
                    tl = video_tier_list(cfg)
                    n_tier = len(tl)
                    order = [(tier_rr + k) % n_tier for k in range(n_tier)] if n_tier else []
                    # 🔴 可用的档排前面：不然免费的刚冷却完又被排到队首，白白撞一次
                    #    （ep11 实测：免费档 503 冷却后，每轮还是先试它，订阅档空着不用）
                    order.sort(key=lambda t: 0 if _tier_ready(t, time.time()) else 1)
                    placed = False
                    _slot_full = False
                    _any_free = False
                    for tidx in order:
                        cap = _tier_cap(tidx)
                        if cap <= 0:
                            continue
                        if tier_used.get(tidx, 0) >= cap:
                            # 🔴 这一档本进程的配额满了 —— 跳过它看下一档，**不要整体干等**。
                            #    旧逻辑一满就 break，结果订阅档 3 路占满后剩下 4 个空槽
                            #    全程闲着，31 镜要跑 3.7 小时（ep11 实测 65 分钟才出 6 个）。
                            #    现在改成：满的档跳过，还有别的档有空位就继续投喂；
                            #    全满才等（_any_free 全 False）。
                            _slot_full = True
                            continue
                        _any_free = True
                        # 限流冷却中的档位直接跳过，别再拿请求去撞墙
                        if not _tier_ready(tidx, time.time()):
                            continue
                        task = _pick_task_for_tier(tidx)
                        if task is None:
                            continue
                        queue.remove(task)
                        try:
                            # force_max_attempts=1 → 这一档只试一次就换下一档，
                            # 不在限流退避里把整个调度线程堵死
                            inflight.append(_submit_one(cfg, task, force_tier=tidx,
                                                        force_max_attempts=1))
                            tier_used[tidx] = tier_used.get(tidx, 0) + 1
                            tier_rr = tidx          # 记住这一档可用，下一轮先用它
                        except SubmitUncertain as e:
                            # 🔴 结果未知：服务端可能已经建任务并扣费。
                            #    绝不能放回队列重试（那是双倍扣钱），写进 _uncertain.json 停下。
                            _mark_uncertain(paths, task, str(e))
                            info("  %s 提交结果未知，已记录到 clips/_uncertain.json，"
                                 "确认后台无此任务再重提" % task.get("shot"))
                            placed = True
                        except SubmitError as e:
                            # 这一档排不上：任务放回队列，交给下一档或下一轮
                            task["assigned_tier"] = None
                            queue.append(task)
                            # tier_rr 不动 → 下一轮从别档开始
                            if "429" in str(e):
                                # 速率限制：日额度用完后是「每 5 分钟 1 次」窗口，
                                # 冷却必须大于 300s，等 180s 会反复撞同一堵墙。
                                tier_cooldown[tidx] = time.time() + 310
                                info("  %s 档被限流，冷却 310s（对齐 5 分钟窗口）" % tl[tidx]["name"])
                            elif "503" in str(e) or "queue_full" in str(e):
                                # 🔴 队列满（503 video_queue_full）也要冷却。
                                #    不冷却的话，占满的档会被每一个任务反复去撞 ——
                                #    ep11 实测：企业档 2 分钟被撞 106 次，日志全是 503，
                                #    而轮询一次都没跑到。
                                tier_cooldown[tidx] = time.time() + 120
                                info("  %s 档队列满，冷却 120s" % tl[tidx]["name"])
                            info("  %s 档排不上（%s），换下一档"
                                 % (tl[tidx]["name"], str(e)[:70]))
                        placed = True
                        break
                    if _slot_full and not _any_free:
                        # 所有档的本进程配额都满了：不再补位，先把 inflight 里的跑完再补。
                        # 🔴 这里必须 break，绝对不能 continue ——
                        #    continue 会跳过后面的**轮询段**，inflight 里的任务永远不被查询，
                        #    整个调度死锁。ep10 实测：日志 15 分钟零输出，三个任务
                        #    一直 pending 0%，而直接查接口 1 秒就返回。
                        break
                    if placed:
                        continue
                    # 有档在冷却 —— 但**不等于要整体干等**：
                    #   只要还有别的档空着且可用，就退出内层回到轮询，下一轮自然会去试它。
                    #   ep11 实测 bug：免费档 503 冷却后直接整体等 120s，
                    #   订阅档明明空着 2 个槽位，却一个镜头都没提交进去。
                    if tier_cooldown:
                        _any_ready = any(
                            _tier_cap(_t) > 0
                            and tier_used.get(_t, 0) < _tier_cap(_t)
                            and _tier_ready(_t, time.time())
                            for _t in order
                        )
                        if not _any_ready:
                            soonest = min(tier_cooldown.values())
                            wait_cd = max(5.0, min(310.0, soonest - time.time()))
                            info("  各档都在限流冷却，%.0fs 后再试" % wait_cd)
                            next_fill = max(next_fill, time.time() + wait_cd)
                        break
                    # 没有冷却信息 → 回落到普通降级链
                    task = runnable[0]
                    queue.remove(task)
                else:
                    task = runnable[0]
                    queue.remove(task)

                try:
                    inflight.append(_submit_one(cfg, task))
                except PaidTierNeedsConfirm as e:
                    # 免费通道都排不上，要用付费档 —— 按策略停下来等人工确认
                    save_json(os.path.join(paths["clips"], "_pending.json"),
                              {"jobs": inflight, "queue": queue})
                    die(str(e))
                except SubmitError as e:
                    tries = int(task.get("tries", 0)) + 1
                    task["tries"] = tries
                    if tries >= rounds:
                        info("  %s 提交 %d 轮仍失败，放弃：%s"
                             % (task["shot"], tries, str(e)[:160]))
                        finished.append({"shot": task["shot"], "status": "failed",
                                         "clip": task["clip"]})
                    else:
                        # 429 是速率限制：退避要长得多，别继续撞墙
                        is_rl = "429" in str(e)
                        wait_s = 120 if is_rl else 45
                        info("  %s 提交 %d 轮仍失败（%s），%ds 后重新排队（第 %d/%d 轮）"
                             % (task["shot"], tries,
                                "速率限制" if is_rl else "队列满", wait_s, tries, rounds))
                        queue.append(task)
                        next_fill = time.time() + wait_s
                        break

        if not inflight:
            continue

        # 全局节流：不管几路任务，一律每 interval 秒查一次
        now = time.time()
        if now - last_poll < interval:
            time.sleep(min(interval - (now - last_poll), max(0.0, deadline - now)))
        if time.time() > deadline:
            save_json(os.path.join(paths["clips"], "_pending.json"),
                      {"jobs": inflight, "queue": queue})
            die("等待超时（%ds）。未完成: %s。已写入 clips/_pending.json，可用 fetch 续查"
                % (int(a.get("timeout", 7200)), ", ".join(j["shot"] for j in inflight)))

        job = inflight.pop(0)   # 轮转，一次只查一个
        try:
            d = agnes_video_status(cfg, job["video_id"], job.get("tier"))
            last_poll = time.time()
        except urllib.error.HTTPError as e:
            last_poll = time.time()
            if e.code == 429:
                info("  接口限流（429），按 %ds 节奏继续" % int(interval))
            else:
                info("  %s 查询失败: HTTP %s" % (job["shot"], e.code))
            inflight.append(job)
            continue
        except Exception as e:
            last_poll = time.time()
            info("  %s 查询失败: %s" % (job["shot"], str(e)[:160]))
            inflight.append(job)
            continue

        st = d.get("status")
        pg = d.get("progress")
        if st == "completed":
            url = d.get("url")
            if not url:
                die("%s 已完成但没有 url 字段" % job["shot"])
            size = download_file(url, job["clip"])
            info("  %s 完成 -> clips/%s.mp4 (%.1f MB)" % (job["shot"], job["shot"], size / 1e6))
            job["status"] = "completed"
            finished.append(job)
            # 释放该档的槽位配额，让这一档能继续投喂新任务
            tidx = job.get("tier")
            if tidx is not None and tier_used.get(tidx, 0) > 0:
                tier_used[tidx] -= 1
        elif st == "failed":
            err = d.get("error") or d.get("message") or json.dumps(d, ensure_ascii=False)[:300]
            info("  %s 失败: %s" % (job["shot"], str(err)[:300]))
            job["status"] = "failed"
            finished.append(job)
            tidx = job.get("tier")
            if tidx is not None and tier_used.get(tidx, 0) > 0:
                tier_used[tidx] -= 1
        else:
            if pg != job["progress"]:
                job["progress"] = pg
                info("  %s %s %s" % (job["shot"], st or "pending",
                                     ("%s%%" % pg) if pg is not None else ""))
            inflight.append(job)

    ok = [j for j in finished if j.get("status") == "completed"]
    bad = [j for j in finished if j.get("status") == "failed"]
    info("视频完成 %d 个%s" % (len(ok), ("，失败: " + ", ".join(j["shot"] for j in bad)) if bad else ""))
    return finished


def cmd_fetch(args):
    """续查/续提任务（读 clips/_pending.json），不会重复提交已入队的任务。"""
    cfg, paths = load_project(args.dir)
    p = os.path.join(paths["clips"], "_pending.json")
    if not os.path.exists(p):
        # 没有在途任务是正常状态（上一轮已经收完了），不是错误
        info("没有待续查任务（clips/_pending.json 不存在）——都已收完")
        return
    raw = load_json(p)
    if isinstance(raw, list):
        jobs, queue = raw, []
    else:
        jobs, queue = raw.get("jobs", []), raw.get("queue", [])
    for j in jobs:
        if j.get("clip") and os.path.exists(j["clip"]):
            j["status"] = "completed"
    result = _run_scheduler(cfg, paths, jobs, queue)
    # 🔴 v2.0.0：只有**全部成功**才清 pending。
    #    之前不管成败一律 os.remove —— 有镜失败时状态被抹掉，
    #    用户既不知道哪个镜没成，也没法只补跑那几个（fetch 读的就是这个文件）。
    bad = [j for j in (result or []) if j.get("status") == "failed"]
    if bad:
        save_json(p, {"jobs": [j for j in result if j.get("status") != "completed"],
                       "queue": []})
        warn("有 %d 个镜头失败，_pending.json 已保留（可用 fetch 继续查）：%s"
             % (len(bad), "、".join(str(j.get("shot")) for j in bad)))
        return
    # 清理 pending 失败不能崩：崩了会丢任务状态，后面无法续查
    try:
        os.remove(p)
    except OSError:
        pass
    info("全部完成，已清理 _pending.json")


def cmd_video(args):
    cfg, paths = load_project(args.dir)
    if getattr(args, "allow_paid", False):
        # 本次任务临时放行付费档（不写回全局配置）
        cfg.setdefault("video", {})["paid_requires_confirm"] = False
        info("已放行付费档（仅本次任务）")
    do_videos(cfg, paths, args.only, args.force, args.wait, prepared_frames=args.prepared_frames)


# ----------------------------------------------------------------------------- recall (复用旧集当回忆)

# 回忆调色：不是为了好看，是为了让观众知道"这段不是现在"。
RECALL_GRADES = {
    "warm": "eq=saturation=0.66:contrast=0.97:brightness=0.03,"
            "colorbalance=rs=0.04:gs=0.01:bs=-0.03",
    "cold": "eq=saturation=0.42:contrast=1.02:brightness=-0.015,"
            "colorbalance=rs=-0.03:bs=0.06",
    "neutral": "eq=saturation=0.55:contrast=0.98",
}


def do_recall(cfg, paths, only=None, force=False, dry=False):
    """把别的剧集（通常是第 1 集）的片段剪成"回忆"放进本集 clips/。

    镜头表里这样写，就不用调 Agnes、不花额度：
        "reuse": {"from": "../clips/S01.mp4", "in": 0.0, "dur": 5.0,
                  "speed": 0.85, "grade": "warm"}
    - from：相对本集根目录（也支持绝对路径）
    - in/dur：源片段的入点与**成片要的长度**（秒）
    - speed：<1 放慢（回忆感），>1 加快，默认 1
    - grade：warm / cold / neutral，叠柔光、颗粒、暗角，原声一律去掉
    """
    exe = have_ffmpeg(cfg)
    if not exe:
        die("找不到 ffmpeg，回忆片段需要它来剪")
    shots = load_json(paths["shots"])["shots"]
    only_set = set(only.split(",")) if only else None
    w, h = RATIO_SIZE.get(cfg["agnes"].get("aspect_ratio", "9:16"), (704, 1280))
    made, skipped = 0, 0
    for shot in shots:
        r = shot.get("reuse") or {}
        if not r:
            continue
        sid = shot["id"]
        if only_set and sid not in only_set:
            continue
        dst = os.path.join(paths["clips"], sid + ".mp4")
        if os.path.exists(dst) and not force:
            skipped += 1
            continue
        src = r.get("from") or ""
        if not os.path.isabs(src):
            src = os.path.normpath(os.path.join(paths["root"], src))
        if not os.path.exists(src):
            warn("%s 复用源不存在: %s" % (sid, src))
            continue
        t_in = max(0.0, float(r.get("in", 0.0)))
        out_dur = float(r.get("dur") or shot.get("duration") or 6.0)
        speed = float(r.get("speed") or 1.0)
        if speed <= 0:
            speed = 1.0
        src_dur = out_dur * speed
        grade = RECALL_GRADES.get((r.get("grade") or "warm").strip(), RECALL_GRADES["warm"])
        chain = ["scale=%d:%d:force_original_aspect_ratio=increase" % (w, h),
                 "crop=%d:%d" % (w, h), "setsar=1"]
        if abs(speed - 1.0) > 1e-3:
            chain.append("setpts=PTS/%.4f" % speed)
        chain += ["fps=24", grade, "gblur=sigma=0.35",
                  "noise=alls=5:allf=t", "vignette=PI/5", "format=yuv420p"]
        cmd = ["-y", "-loglevel", "error",
               "-ss", "%.3f" % t_in, "-t", "%.3f" % src_dur, "-i", src,
               "-an", "-vf", ",".join(chain),
               "-c:v", "libx264", "-preset", "medium", "-crf", "17",
               "-pix_fmt", "yuv420p", "-movflags", "+faststart", dst]
        if dry:
            print("%s  <- %s [%.2f, %.2f] x%.2f  %s" % (sid, os.path.basename(src), t_in,
                                                        t_in + src_dur, speed,
                                                        (r.get("grade") or "warm")))
            continue
        try:
            ff_run(exe, cmd)
        except SystemExit:
            warn("%s 回忆片段剪失败" % sid)
            continue
        got = ff_duration(dst, exe)
        if got is None or got < out_dur * 0.8:
            warn("%s 只有 %.2fs（想要 %.2fs），源片段可能不够长" % (sid, got or 0, out_dur))
        else:
            info("%s 回忆片段 %.2fs（源 %s 从 %.2fs 起%s）"
                 % (sid, got, os.path.basename(src), t_in,
                    "" if abs(speed - 1) < 1e-3 else "，%.2f 倍速" % speed))
        made += 1
    info("回忆片段：新剪 %d 条，跳过 %d 条 -> clips/" % (made, skipped))


def cmd_recall(args):
    cfg, paths = load_project(args.dir)
    do_recall(cfg, paths, getattr(args, "only", None),
              getattr(args, "force", False), getattr(args, "dry_run", False))


# ----------------------------------------------------------------------------- voice (edge-tts)

def have_edge_tts():
    try:
        import edge_tts  # noqa: F401
        return True
    except Exception:
        return False


_EDGE_VOICE_NAMES = None


def edge_voice_names():
    """edge-tts 实际支持的声线名集合（查一次缓存在进程里）。

    🔴 为什么必须有这个：edge-tts 遇到不存在的声线名**不报错**，只是返回空音频，
    上层只能拿到 NoAudioReceived —— 结果就是「配音命令跑成功了，但某个角色的台词全是哑的」。
    ep06 就因为写了 zh-CN-XiaomoNeural / zh-CN-YunyeNeural（两个都不存在），
    小猪弟弟和羊大爷的 8 句台词全部静音，日志里只有一行 warn。查不到返回 None（不阻断）。
    """
    global _EDGE_VOICE_NAMES
    if _EDGE_VOICE_NAMES is not None:
        return _EDGE_VOICE_NAMES
    try:
        r = subprocess.run([sys.executable, "-m", "edge_tts", "--list-voices"],
                           capture_output=True, text=True, timeout=40)
        names = set()
        for line in (r.stdout or "").splitlines():
            for tok in line.replace("|", " ").split():
                if tok.count("-") >= 2 and tok.endswith("Neural") and tok[0].isalpha():
                    names.add(tok)
        _EDGE_VOICE_NAMES = names or None
    except Exception:
        _EDGE_VOICE_NAMES = None
    return _EDGE_VOICE_NAMES


def _assert_voices_valid(char_voice, vcfg):
    """配音前把不存在的声线名拦下来，别让它静默变成空音频。"""
    valid = edge_voice_names()
    if not valid:
        return
    default_provider = (vcfg.get("provider") or "edge").lower()
    if default_provider == "doubao":
        return
    bad = []
    for name, voice in (char_voice or {}).items():
        if not voice:
            continue
        # 只校验走 edge 的角色；豆包声线是另一套命名
        spk = _spk_conf(vcfg, name) or {}
        if (spk.get("provider") or default_provider) == "doubao":
            continue
        if voice not in valid:
            bad.append((name, voice))
    if not bad:
        return
    zh = sorted(v for v in valid if v.startswith("zh-"))
    die("这些角色的配音声线不存在：%s\n"
        "  edge-tts 可用中文声线：%s\n"
        "  ⚠ 不存在的声线不会报错，只会返回空音频 —— 台词会变成哑的。请改成上面任意一个。"
        % ("、".join("%s → %s" % (n, v) for n, v in bad), ", ".join(zh)))


def _spk_conf(cfg, speaker):
    """取某个说话人的独立 TTS 配置（可以按角色换 provider / 音色 / 语速）。

    以前 voices 下每个角色只能写一个音色名，provider 是全局的，
    双人对白就没法做到"男的走豆包、女的走 edge"。现在允许写成对象：
        "girl": {"provider": "edge", "voice": "zh-CN-XiaoyiNeural", "rate": "-12%"}
    写字符串的旧配置继续兼容。
    """
    v = cfg.get("voices") or {}
    c = v.get(speaker)
    if speaker == "VO" and not isinstance(c, dict):
        c = v.get("VO")
    return c if isinstance(c, dict) else {}


def _voice_for(cfg, speaker):
    v = cfg.get("voices") or {}
    if speaker == "VO":
        c = v.get("VO") or v.get("default")
    else:
        c = v.get(speaker) or v.get("default")
    if isinstance(c, dict):
        # 角色配置写成对象时，voice 可能故意留空（走豆包靠 style 描述音色）。
        # 这时日志如果回落到 voices.default 会显示成别人的音色，非常容易误判，所以标出来。
        if c.get("voice"):
            return c.get("voice")
        if c.get("style"):
            return "doubao:%s" % c["style"][:12]
        return v.get("default") or "zh-CN-XiaoxiaoNeural"
    return c or "zh-CN-XiaoxiaoNeural"


def _doubao_tts(cfg, txt, dst, rate_pct=0, style=None, tail=None, model=None):
    """豆包 Seed-Audio 语音合成（https://openspeech.bytedance.com/api/v3/tts/create）。

    走 text_prompt：「角色描述 + 台词」一句自然语言，模型自己决定情绪和停顿，
    比 edge-tts 的逐字朗读强一个量级。返回 (ok, err)。

    style / tail / model 可按角色覆盖（双人对白里男声走豆包、女声走 edge 时用得上）。
    """
    vcfg = cfg.get("voices") or {}
    db = vcfg.get("doubao") or {}
    key = (db.get("key") or "").strip()
    if not key:
        return False, "未配置 voices.doubao.key（豆包语音合成 API Key）"
    style = (style if style is not None else (db.get("style") or "")).strip()
    tail = (tail if tail is not None else (db.get("tail") or "")).strip()
    prompt = "%s“%s”" % (style, txt)
    if tail:
        prompt += "。" + tail
    body = {
        "model": model or db.get("model") or "seed-audio-1.0",
        "text_prompt": prompt,
        "audio_config": {
            "format": "mp3",
            "sample_rate": 48000,
            "pitch_rate": int(db.get("pitch_rate") or 0),
            "speech_rate": int(rate_pct),
            "loudness_rate": int(db.get("loudness_rate") or 0),
        },
        "watermark": {},
    }
    url = db.get("endpoint") or "https://openspeech.bytedance.com/api/v3/tts/create"
    attempts = int(db.get("attempts") or 3)
    last = ""
    for i in range(attempts):
        try:
            req = urllib.request.Request(
                url, data=json.dumps(body).encode("utf-8"),
                headers={"Content-Type": "application/json", "X-Api-Key": key})
            with urllib.request.urlopen(req, timeout=300) as r:
                d = json.loads(r.read().decode("utf-8"))
            raw = base64.b64decode(d.get("audio") or "")
            if not raw:
                last = "返回里没有 audio 字段：%s" % json.dumps(d, ensure_ascii=False)[:200]
            else:
                with open(dst, "wb") as f:
                    f.write(raw)
                return True, ""
        except urllib.error.HTTPError as e:
            last = "HTTP %s: %s" % (e.code, e.read().decode("utf-8", "ignore")[:200])
            if e.code in (400, 401, 403):
                break
        except Exception as e:
            last = str(e)[:200]
        time.sleep(min(20, 3 * (i + 1)))
    return False, last


def _trim_pauses(exe, src, dst, keep=0.45):
    """把豆包生成的长停顿压到 keep 秒，其余音频原样保留。

    豆包爱插 1.8~2.3 秒的戏，单句独白听着舒服，塞镜头里就超长了。
    """
    try:
        ff_run(exe, ["-y", "-loglevel", "error", "-i", src, "-af",
                     "silenceremove=start_periods=0:start_silence=0.08:"
                     "stop_periods=-1:stop_duration=%.2f:stop_silence=%.2f:"
                     "stop_threshold=-38dB" % (keep, keep),
                     "-ar", "44100", "-ac", "1", "-b:a", "192k", dst])
        return True
    except SystemExit:
        return False


def _tts_one(cfg, voice, txt, dst, rate_pct=None, pitch=None, spk=None):
    """跑一次 TTS。provider=edge（默认）走 edge-tts，provider=doubao 走豆包。

    spk：该说话人的独立配置（dict）。里面写了 provider 就按它走，
    这样一集里可以男声豆包、女声 edge。
    """
    vcfg = cfg.get("voices") or {}
    spk = spk or {}
    provider = (spk.get("provider") or vcfg.get("provider") or "edge")
    if provider == "doubao":
        # 语速：调用方已经算好的 rate_pct 优先；没给就用该角色的 rate / 全局 rate
        if rate_pct is None:
            raw = spk.get("rate", vcfg.get("rate")) or "0"
            rate_pct = int(str(raw).replace("%", "") or 0)
        db = vcfg.get("doubao") or {}
        return _doubao_tts(cfg, txt, dst, rate_pct=rate_pct,
                           style=(spk.get("style") if spk.get("style") is not None
                                  else db.get("style")),
                           tail=(spk.get("tail") if spk.get("tail") is not None
                                 else db.get("tail")),
                           model=spk.get("model"))

    # ---- edge-tts：rate/pitch 必须用 = 连接（+/- 开头会被 argparse 当选项）
    cmd = [sys.executable, "-m", "edge_tts", "--voice", voice,
           "--text", txt, "--write-media", dst]
    slow = 0
    if rate_pct is not None:
        # edge-tts 的语速解析要求 "+N%" / "-N%"，但 N 为负时微软端会返回
        # "No audio was received"（负语速在 SSML 里是非法值）。
        # 降速改用 pitch 补偿：语速夹到 0%，靠降调实现"念得更慢更沉"的效果。
        pct = int(rate_pct)
        if pct < 0:
            slow = -pct               # 降速幅度记下来，用 pitch 补
            pct = 0
        r = "%+d%%" % pct
    else:
        r = spk.get("rate", vcfg.get("rate"))
        # 配置里直接写了负语速（如 "-6%"）也要走降调补偿，不能直接丢给 edge-tts
        if r and str(r).startswith("-"):
            try:
                slow = abs(int(str(r).replace("%", "").replace("-", "") or 0))
                r = "+0%%"
            except ValueError:
                slow = 0
    if r:
        cmd += ["--rate=%s" % str(r)]
    pt = pitch if pitch is not None else spk.get("pitch", vcfg.get("pitch"))
    if slow:
        # 降速对应的降调：每 10% 降速约降 2Hz 音高
        base_pt = 0
        if pt:
            try:
                base_pt = int(str(pt).replace("%", "").replace("+", "").replace("Hz", "") or 0)
            except ValueError:
                base_pt = 0
        pt = "%+dHz" % (base_pt - 2 * (slow // 10))
    if pt:
        cmd += ["--pitch=%s" % str(pt)]
    # 注意：voices.volume 是混音时的增益倍数（如 1.6），不是 edge-tts 的 "+10%"。
    # 要给 edge-tts 调音量得写 voices.tts_volume = "+10%"，别拿 volume 直接传。
    tv = spk.get("tts_volume", vcfg.get("tts_volume"))
    if tv and "%" in str(tv):
        cmd += ["--volume=%s" % str(tv)]
    pr = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=300)
    if pr.returncode != 0 or not os.path.exists(dst):
        err = pr.stderr.decode("utf-8", "ignore")[-200:]
        # 回退：带 rate/pitch 失败时，去掉这两个参数再试一次（至少要出人声）
        if any(a.startswith("--rate") or a.startswith("--pitch") for a in cmd):
            cmd2 = [a for a in cmd if not a.startswith("--rate") and not a.startswith("--pitch")]
            pr2 = subprocess.run(cmd2, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 timeout=300)
            if pr2.returncode == 0 and os.path.exists(dst):
                return True, ""
            err = err + " | 回退后仍失败: " + pr2.stderr.decode("utf-8", "ignore")[-120:]
        return False, err
    return True, ""


def _pct(x):
    return int(round(x))


def do_voice(cfg, paths, force=False, only=None, fit=True):
    """把每一镜的 line 用 edge-tts 念成 audio/vo/<sid>.mp3，按角色分配音色。

    only：只生成这些镜号（集合）；None = 全部。
    fit：合成后如果比该镜时长还长，自动提语速重合成（最多提到 base+16%），
         保证配音一定塞得进画面，不用回头重剪。
    """
    shots = load_json(paths["shots"])["shots"]
    lines = [s for s in shots if (s.get("line") or "").strip()]
    if only:
        lines = [s for s in lines if s["id"] in only]
    if not lines:
        info("没有台词，跳过配音")
        return []
    if not have_edge_tts():
        warn("未安装 edge-tts，跳过配音（pip install edge-tts）")
        return []
    vcfg = cfg.get("voices") or {}
    exe = have_ffmpeg(cfg)
    vo_dir = os.path.join(paths["audio"], "vo")
    os.makedirs(vo_dir, exist_ok=True)
    stored = load_json(paths["shots"], {"shots": []})
    char_voice = {c.get("name"): c.get("voice") for c in stored.get("characters", []) if c.get("voice")}
    _assert_voices_valid(char_voice, vcfg)
    made = []
    for s in lines:
        sid = s["id"]
        dst = os.path.join(vo_dir, sid + ".mp3")
        if os.path.exists(dst) and not force:
            made.append(dst)
            continue
        speaker = s.get("speaker") or s.get("char")
        parts = [(speaker, s["line"])]
        for x in (s.get("extra_lines") or []):
            if (x.get("line") or "").strip():
                parts.append((x.get("speaker") or speaker, x["line"]))

        # 每个说话人可能有自己的 provider / 语速（男声豆包、女声 edge 这类）
        spk_confs = {spk: _spk_conf(cfg, spk) for spk, _ in parts}
        is_doubao = ((vcfg.get("provider") or "edge") == "doubao"
                     or any((c.get("provider") or "") == "doubao" for c in spk_confs.values()))
        if is_doubao:
            base_rate = float((vcfg.get("doubao") or {}).get("speech_rate") or 0)
            step, max_rate = 8.0, base_rate + 48
        else:
            base_rate = float(str(vcfg.get("rate") or "+0%").replace("%", "") or 0)
            step, max_rate = 3.0, base_rate + 16
        limit = float(s.get("duration") or 0) - 0.30
        rate_now = base_rate
        attempt = 0
        while True:
            tmp_parts = []
            ok = True
            for k, (spk, txt) in enumerate(parts):
                voice = char_voice.get(spk) or _voice_for(cfg, spk)
                conf = spk_confs.get(spk) or {}
                part = "%s.part%d.mp3" % (dst, k)
                info("%s 配音（%s）：%s" % (sid, conf.get("voice") or voice, txt))
                # 各角色自己的基准语速 + 本次为塞进画面追加的量
                try:
                    pbase = float(str(conf.get("rate", vcfg.get("rate") or "+0%"))
                                  .replace("%", "") or 0)
                except Exception:
                    pbase = base_rate
                good, err = _tts_one(cfg, voice, txt, part,
                                     rate_pct=_pct(pbase + (rate_now - base_rate)),
                                     spk=conf)
                if not good:
                    warn("%s 配音失败：%s" % (sid, err))
                    ok = False
                    break
                tmp_parts.append(part)
            if not ok:
                break

            # 多句先拼成一整条
            if len(tmp_parts) == 1:
                raw = tmp_parts[0]
            else:
                raw = dst + ".join.mp3"
                args = ["-y", "-loglevel", "error"]
                for tp in tmp_parts:
                    args += ["-i", tp]
                fc = "".join("[%d:a]" % i for i in range(len(tmp_parts)))
                args += ["-filter_complex", "%sconcat=n=%d:v=0:a=1[out]" % (fc, len(tmp_parts)),
                         "-map", "[out]", "-b:a", "192k", raw]
                try:
                    ff_run(exe, args)
                except SystemExit:
                    warn("%s 多句配音拼接失败" % sid)
                    ok = False
                    break

            # 豆包爱插长停顿，先压到 0.45s 再量时长
            if is_doubao and exe:
                keep = float((vcfg.get("doubao") or {}).get("trim_pause") or 0.45)
                trimmed = dst + ".trim.mp3"
                if _trim_pauses(exe, raw, trimmed, keep=keep):
                    if os.path.abspath(raw) != os.path.abspath(trimmed):
                        try:
                            os.remove(raw)
                        except Exception:
                            pass
                    raw = trimmed

            # 塞不进画面就提语速再来一遍
            real = ff_duration(raw, exe)
            if fit and limit > 0 and real > limit and attempt < 6:
                rate_now = min(max_rate, rate_now + step)
                info("  %s 配音 %.2fs 超镜长 %.2fs，语速提到 %+d%% 重来"
                     % (sid, real, limit, _pct(rate_now)))
                # 不删中间文件（批量删除会被安全钩子拦下并中断进程），
                # 临时名固定，下一轮直接覆盖写
                attempt += 1
                continue
            if fit and limit > 0 and real > limit:
                warn("%s 配音仍超镜长（%.2fs > %.2fs），建议改成更短的句子" % (sid, real, limit))
            break

        if not ok:
            continue

        # 后处理：房间感/压缩/去齿音（角色级优先，其次项目级 voices.postfilter）
        main_conf = spk_confs.get(parts[0][0]) or {}
        pf = (main_conf.get("postfilter") or vcfg.get("postfilter") or "").strip()
        if pf and exe and os.path.exists(raw):
            try:
                ff_run(exe, ["-y", "-loglevel", "error", "-i", raw, "-af", pf,
                             "-ar", "44100", "-ac", "1", "-b:a", "192k", dst])
            except SystemExit:
                warn("%s 配音后处理失败，用干声" % sid)
                shutil.copyfile(raw, dst)
            pass
        else:
            if os.path.abspath(raw) != os.path.abspath(dst):
                shutil.move(raw, dst)
            pass
        made.append(dst)
    info("配音 %d 句 -> audio/vo/" % len(made))
    return made


def cmd_voice(args):
    cfg, paths = load_project(args.dir)
    do_voice(cfg, paths, force=args.force,
             fit=not getattr(args, "no_fit", False))


# ----------------------------------------------------------------------------- assemble

def _ass_time(t):
    h = int(t // 3600)
    m = int((t % 3600) // 60)
    s = t % 60
    return "%d:%02d:%05.2f" % (h, m, s)


def _ass_text(t):
    return (t.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}")
             .replace("\n", "\\N"))


def write_subs(cfg, paths, timed_lines):
    """生成 ASS 字幕。timed_lines = [(shot, start_sec, end_sec), ...]，时间已经对准真实人声。"""
    w, h = OUT_SIZE.get(cfg["agnes"].get("aspect_ratio", "9:16"), (704, 1280))
    font_size = max(26, int(w * 0.058))
    rows = [
        "[Script Info]", "ScriptType: v4.00+",
        "PlayResX: %d" % w, "PlayResY: %d" % h, "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        "Style: Default,Microsoft YaHei,%d,&H00FFFFFF,&H000000FF,&H00141414,&H78000000,"
        "0,0,0,0,100,100,0,0,1,3,1,2,40,40,140,1" % font_size,
        "", "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    count = 0
    for item in timed_lines:
        shot, start, end = item[0], item[1], item[2]
        shot_start = item[3] if len(item) > 3 else start
        shot_dur = item[4] if len(item) > 4 else max(0.0, end - shot_start)
        # 🔴 一镜多句必须逐句出一条字幕，并按字数把 VAD 给的人声区间切分。
        #    以前只取 shot["line"]（第一句），三句的镜只显示第一句，
        #    观众听到「多了抢味」却看不到字幕（ep12 实测）。
        seq = [(x.get("line") or "").strip() for x in (shot.get("lines") or [])]
        seq = [x for x in seq if x]
        if not seq:
            one = (shot.get("line") or "").strip()
            seq = [one] if one else []
        if shot.get("id") in ("S04","S05","S26"):
            print("DBG", shot.get("id"), "start=%.2f end=%.2f shot_start=%.2f dur=%.2f seq=%s"
                  % (start, end, shot_start, shot_dur, seq))
        if not seq or end <= start:
            continue
        total = sum(len(x) for x in seq) or 1
        cur = start
        span = end - start
        # 🔴 VAD 有时只框到第一两个音节（ep12 S04：三句 14 字只给了 1.0 秒，
        #    结果每句 0.15 秒，根本看不清）。按字数反推需要的时间，不够就往下延。
        need = total / 4.6 + 0.3 * (len(seq) - 1)
        if span < need * 0.9:
            # VAD 框歪了（ep12 S04：14 字只框到最后 1 秒），回到镜头起点按字数重排，
            # 并且不越过本镜末尾。
            start = shot_start + 0.6
            span = min(need, max(0.6, shot_dur - 0.6 - 0.05))
            end = start + span
        for k, text in enumerate(seq):
            d = span * len(text) / total
            s0 = cur
            s1 = min(end, cur + d - (0.05 if k < len(seq) - 1 else 0.0))
            cur += d
            if s1 <= s0:
                continue
            rows.append("Dialogue: 0,%s,%s,Default,,0,0,0,,%s"
                        % (_ass_time(s0), _ass_time(s1), _ass_text(text)))
            count += 1
    path = os.path.join(paths["out"], "_subs.ass")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(rows) + "\n")
    return path if count else None


def _split_sub(text, max_chars=14):
    """长句在中点附近的标点处切两条，避免 ASS 自动换行变成歪的两排。"""
    text = (text or "").strip()
    if len(text) <= max_chars:
        return [text]
    mid = len(text) / 2.0
    cand = [i + 1 for i, ch in enumerate(text)
            if ch in "，。！？、；…—" and 4 <= i + 1 <= len(text) - 4]
    cut = min(cand, key=lambda i: abs(i - mid)) if cand else int(mid)
    return [text[:cut].strip(), text[cut:].strip()]


def write_shot_subs(paths, entries, max_chars=14, size=38, margin_v=150):
    """按镜头表里的 shot["subs"] 生成逐句 ASS。

    subs 写的是本镜内的相对时间，转场/收紧改动时间轴后会自动跟着走：
        "subs": [{"t": 0.2, "d": 1.4, "text": "趁热喝，不加糖。"}]
    长句自动切成前后两条，时长按字数比例分配，保证每排不超过 max_chars。
    margin_v：字幕距底部像素。裁掉画面底部后要调小，否则字幕会贴着画面下沿。
    """
    rows = []
    head = [
        "[Script Info]",
        "ScriptType: v4.00+",
        "PlayResX: 704",
        "PlayResY: 1280",
        "WrapStyle: 2",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
        "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, "
        "ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, "
        "MarginL, MarginR, MarginV, Encoding",
        "Style: Default,Microsoft YaHei,%d,&H00FFFFFF,&H000000FF,&H00141414,"
        "&H78000000,0,0,0,0,100,100,0,0,1,3,1,2,40,40,%d,1" % (size, margin_v),
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    count = 0
    for e in entries:
        subs = e["shot"].get("subs") or []
        for s in subs:
            text = (s.get("text") or "").strip()
            if not text:
                continue
            t0 = e["start"] + float(s.get("t", 0.0))
            d = float(s.get("d", 2.0))
            parts = _split_sub(text, max_chars)
            if len(parts) == 1:
                segs = [(t0, t0 + d, parts[0])]
            else:
                total_chars = sum(len(x) for x in parts) or 1
                segs, cur = [], t0
                for p in parts:
                    dd = max(0.7, d * len(p) / total_chars)
                    segs.append((cur, cur + dd - 0.06, p))
                    cur += dd
            for a, b, txt in segs:
                if b <= a:
                    continue
                rows.append("Dialogue: 0,%s,%s,Default,,0,0,0,,%s"
                            % (_ass_time(a), _ass_time(b), _ass_text(txt)))
                count += 1
    if not count:
        return None
    path = os.path.join(paths["out"], "_subs_shots.ass")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(head + rows) + "\n")
    return path


def detect_speech(cfg, clip, exe):
    """在片段的音轨里找出真正有人声的时间段（能量 + 基频周期性）。

    返回 [(start, end), ...]（相对片段开头的秒数）。检测不到就返回 []。
    """
    try:
        p = subprocess.run([exe, "-v", "error", "-i", clip, "-ac", "1", "-ar", "16000",
                            "-f", "s16le", "-acodec", "pcm_s16le", "-"],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=FF_TIMEOUT)
        raw = p.stdout
        if not raw:
            return []
        import struct
        n = len(raw) // 2
        data = struct.unpack("<%dh" % n, raw[:n * 2])
        sr = 16000
        frame = int(sr * 0.04)
        hop = int(sr * 0.02)
        feats = []
        for st in range(0, max(0, n - frame), hop):
            seg = data[st:st + frame]
            e = sum(x * x for x in seg) / len(seg)
            best = 0.0
            if e > 300:
                for lag in range(int(sr / 320), int(sr / 70)):
                    num = sum(seg[i] * seg[i + lag] for i in range(0, len(seg) - lag, 4))
                    den = math.sqrt(
                        sum(seg[i] * seg[i] for i in range(0, len(seg) - lag, 4)) *
                        sum(seg[i + lag] * seg[i + lag] for i in range(0, len(seg) - lag, 4))) or 1
                    c = num / den
                    if c > best:
                        best = c
            feats.append((st / sr, e, best))
        if not feats:
            return []
        p90 = sorted(f[1] for f in feats)[int(len(feats) * 0.9)]
        thr = max(300, p90 * 0.12)
        segs = []
        for t, e, b in feats:
            if e > thr and b > 0.5:
                if segs and t - segs[-1][1] < 0.35:
                    segs[-1][1] = t + 0.04
                else:
                    segs.append([t, t + 0.04])
        return [(a, b) for a, b in segs if b - a >= 0.25]
    except Exception as e:
        warn("人声检测失败（%s），跳过该镜字幕" % str(e)[:120])
        return []


def _parse_transition(spec):
    """dissolve:0.7 / fadewhite:0.4 / fadeblack:0.5 -> (xfade 名称, 秒数)"""
    raw = (spec or "").strip().lower()
    if raw in ("", "none"):
        return None, 0.0
    name, _, dur = raw.partition(":")
    table = {"dissolve": "fade", "fade": "fade", "fadewhite": "fadewhite",
             "white": "fadewhite", "fadeblack": "fadeblack", "black": "fadeblack"}
    kind = table.get(name, "fade")
    try:
        d = float(dur) if dur else 0.7
    except Exception:
        d = 0.7
    return kind, max(0.1, min(2.0, d))


def _xfade_chain(exe, clips, durs, trans, kinds, dst, with_audio=False, crop_bottom=0):
    """逐段转场拼接：trans[i]/kinds[i] 是第 i-1 段到第 i 段之间的转场。

    trans 全是 0.04 时等价于硬切；不同边界可以用不同转场与时长。

    crop_bottom：裁掉底部多少像素。用来去掉视频模型自己烧进画面的字幕/水印
    （提示词写了 no on-screen text 也不一定管用），顺带让竖屏比例更标准。
    返回合成后的总时长。
    """
    args = ["-y", "-loglevel", "error"]
    for c in clips:
        args += ["-i", c]
    parts = []
    prev = "[0:v]"
    L = float(durs[0])
    # 🔴 xfade 的 offset 必须留出至少一帧的余量（实测 ep03 踩过）。
    #    现象：offset + duration 正好等于前一段时长时，xfade 会**静默截断整条链**——
    #    10 段拼出来只有 7.33 秒（只剩第 3 段），ffmpeg 退出码还是 0，不报错。
    #    根因：容器时长是「帧数 / 帧率」的近似值，offset 用四舍五入的时长算出来
    #    会比真实末帧时间戳晚一点点，xfade 找不到重叠区就退化成「只取后一段」。
    #    修法：offset 减一帧（1/24 秒）留安全边，并按 offset 后的真实长度累加 L，
    #    避免误差一路累积到后面几段。
    FRAME = 1.0 / 24.0
    for i in range(1, len(clips)):
        d = float(trans[i])
        out = "[v%d]" % i
        off = max(0.0, L - d - FRAME)
        parts.append("%s[%d:v]xfade=transition=%s:duration=%.3f:offset=%.4f%s"
                     % (prev, i, kinds[i], d, off, out))
        prev = out
        L = off + float(durs[i])
    # 底部裁切：xfade 链之后再裁，避免每段裁切导致尺寸不一致
    if crop_bottom and crop_bottom > 0:
        parts.append("%scrop=iw:ih-%d,setsar=1[vc]" % (prev, int(crop_bottom)))
        prev = "[vc]"
    maps = ["-map", prev]
    if with_audio:
        ap = "[0:a]"
        for i in range(1, len(clips)):
            out = "[a%d]" % i
            parts.append("%s[%d:a]acrossfade=d=%.3f:c1=tri:c2=tri%s"
                         % (ap, i, float(trans[i]), out))
            ap = out
        maps += ["-map", ap, "-c:a", "aac", "-b:a", "160k"]
    else:
        maps += ["-an"]
    # 滤镜链长（51 镜 = 50 个 xfade）时命令行会超 Windows 长度限制 → 写文件
    fc_path = os.path.join(os.path.dirname(dst) or ".", "_xfade_filter.txt")
    with open(fc_path, "w", encoding="utf-8") as f:
        f.write(";".join(parts))
    args += ["-filter_complex_script", fc_path] + maps + [
        "-c:v", "libx264", "-preset", "medium", "-crf", "19",
        "-pix_fmt", "yuv420p", "-movflags", "+faststart", dst]
    try:
        ff_run(exe, args)
    finally:
        if os.path.exists(fc_path):
            os.remove(fc_path)
    return L


def _xfade_concat(exe, clips, durs, kind, dur, dst, with_audio=False):
    """用 xfade 拼视频；with_audio=True 时音频也做 acrossfade，不丢台词原声。"""
    n = len(clips)
    return _xfade_chain(exe, clips, durs, [0.0] + [float(dur)] * (n - 1),
                        ["none"] + [kind] * (n - 1), dst, with_audio=with_audio)


def _tighten_entries(cfg, paths, entries, exe):
    """按人声位置收紧片段：砍掉开口前的长时间静音，尾部留一点反应。

    专治"一句台词撑 7 秒、前 6 秒干站着"。裁完会重算 timecode。
    """
    work_dir = os.path.join(paths["out"], "_tight")
    os.makedirs(work_dir, exist_ok=True)
    changed = 0
    for e in entries:
        shot = e["shot"]
        if not (shot.get("line") or "").strip():
            continue
        if shot.get("tighten") is False:
            info("%s 按 tighten=false 跳过收紧（关键动作在台词之后）" % shot["id"])
            continue
        try:
            segs = detect_speech(cfg, e["clip"], exe)
        except Exception:
            continue
        if not segs:
            continue
        dur = e["duration"]
        s0, s1 = segs[0][0], segs[-1][1]
        head = max(0.0, s0 - 0.5)
        tail = min(dur, s1 + 0.9)
        if tail - head < 1.6:
            continue
        if head < 0.5 and tail > dur - 0.5:
            continue
        dst = os.path.join(work_dir, shot["id"] + ".mp4")
        ff_run(exe, ["-y", "-loglevel", "error", "-ss", "%.3f" % head, "-to", "%.3f" % tail,
                     "-i", e["clip"], "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                     "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k",
                     "-movflags", "+faststart", dst])
        info("%s 收紧：开口在 %.2fs，砍掉头部 %.2fs，成段 %.2fs"
             % (shot["id"], s0, head, tail - head))
        e["clip"] = dst
        e["duration"] = tail - head
        changed += 1
    if changed:
        t = 0.0
        for e in entries:
            e["start"] = t
            t += e["duration"]
    return changed


def _bgm_segments(entries):
    """按 shot.bgm（0-1）把时间轴切成音量段。没写 bgm 的镜头沿用上一段音量。"""
    segs = []
    for e in entries:
        v = e["shot"].get("bgm")
        if v is None:
            if not segs:
                continue
            v = segs[-1]["v"]
        v = max(0.0, min(1.5, float(v)))
        if segs and abs(segs[-1]["v"] - v) < 1e-4:
            segs[-1]["dur"] += e["duration"]
        else:
            segs.append({"start": e["start"], "dur": e["duration"], "v": v})
    return segs


def build_bgm_chain(bgm_idx, entries, total, fade=0.45, tail=3.0):
    """按镜头给定的 bgm 音量生成分段包络链。

    音乐素材本身按原时间轴切片，拼回去仍是同一首连贯的曲子，
    只是每段音量不同 —— 这样"什么时候有音乐、多大声"可以逐镜控制。
    段间用 0.8s 淡入淡出，边界正好落在镜头切换点上，听感像换气。
    """
    segs = _bgm_segments(entries)
    if not segs:
        return None
    used = segs[-1]["start"] + segs[-1]["dur"]
    if used < total - 0.05:
        segs[-1]["dur"] += total - used
    parts, labels = [], []
    n = len(segs)
    for i, s in enumerate(segs):
        st, d, v = s["start"], s["dur"], s["v"]
        f = ("[%d:a]atrim=%.3f:%.3f,asetpts=PTS-STARTPTS,apad,atrim=0:%.3f,"
             "aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo,volume=%.3f"
             % (bgm_idx, st, st + d, d, v))
        if v > 0.001:
            if i > 0:
                f += ",afade=t=in:st=0:d=%.2f" % min(fade, d / 3.0)
            if i < n - 1:
                f += ",afade=t=out:st=%.2f:d=%.2f" % (max(0.0, d - fade), min(fade, d / 3.0))
            else:
                f += ",afade=t=out:st=%.2f:d=%.2f" % (max(0.0, d - tail), min(tail, d / 3.0))
        parts.append(f + "[b%d]" % i)
        labels.append("[b%d]" % i)
    parts.append("%sconcat=n=%d:v=0:a=1[mus]" % ("".join(labels), n))
    return parts


def _load_sfx():
    """加载同目录的 sfx.py（拟音合成库）。"""
    try:
        import sfx as m
        return m
    except ImportError:
        d = os.path.dirname(os.path.abspath(__file__))
        if d not in sys.path:
            sys.path.insert(0, d)
        import sfx as m
        return m


def db_to_gain(db):
    return 10.0 ** (float(db) / 20.0)


def collect_sfx(paths, entries, exe=None):
    """把镜头表里的 sfx 线索摊到绝对时间轴，缺的音效现场合成。

    每镜可写（at 是本镜内的秒数，gain 是 dB，相对音效峰值 -3dBFS）：
        "sfx": [{"at": 2.6, "kind": "glass", "gain": -22},
                {"at": 0.0, "kind": "rain", "dur": 42, "gain": -32}]
    也可写成简写 "sfx": ["tick", "whoosh"]（默认落在镜头开头、-12dB）。
    """
    m = _load_sfx()
    bank = os.path.join(paths["audio"], "sfx")
    os.makedirs(bank, exist_ok=True)
    cues = []
    for e in entries:
        for c in (e["shot"].get("sfx") or []):
            if isinstance(c, str):
                c = {"kind": c}
            kind = (c.get("kind") or "").strip()
            if not kind:
                continue
            dur = c.get("dur")
            # 优先用真实音效文件（audio/sfx/<kind>.wav|mp3|ogg|m4a），没有再现场合成
            dst = None
            for ext in (".wav", ".mp3", ".ogg", ".m4a", ".flac"):
                cand = os.path.join(bank, kind + ext)
                if os.path.exists(cand):
                    dst = cand
                    break
            if dst is None:
                name = kind if not dur else "%s_%g" % (kind, float(dur))
                dst = os.path.join(bank, name + ".wav")
            if not os.path.exists(dst):
                try:
                    m.build(kind, dur, dst)
                except Exception as ex:
                    warn("%s 音效 %s 合成失败：%s" % (e["shot"]["id"], kind, ex))
                    continue
            # 🔴 字段名兼容（实测 ep04/ep05 全部音效都被压成默认 -12dB）：
            #    镜头表里写的是 `gain_db`，而这里只读 `gain`，
            #    读不到就静默落到默认值 -12——**所有音效力度全废**，
            #    而且不报错，很难发现（成片照常出，只是炒菜声、火焰声都不够响）。
            #    现在两种名字都认，`gain_db` 优先。
            g = c.get("gain_db")
            if g is None:
                g = c.get("gain")
            if g is None:
                g = -12
            cues.append({
                "path": dst,
                "kind": kind,
                "shot": e["shot"]["id"],
                "start": max(0.0, e["start"] + float(c.get("at", 0.0))),
                "gain": db_to_gain(g),
                "gain_db": float(g),
            })
    return cues


def _timeline(paths, exe):
    """按片段实际时长排时间轴（不做收紧），给独立叠加用。"""
    shots = load_json(paths["shots"])["shots"]
    entries = []
    t = 0.0
    for shot in shots:
        p = os.path.join(paths["clips"], shot["id"] + ".mp4")
        if not os.path.exists(p):
            continue
        d = ff_duration(p, exe)
        entries.append({"shot": shot, "clip": p, "duration": d, "start": t})
        t += d
    return entries, t


def do_sfx(cfg, paths, into=None, out=None):
    """音效：生成素材，或把音效叠到已有成片上（视频流直接复制，不重编码）。"""
    exe = have_ffmpeg(cfg)
    if not exe:
        die("找不到 ffmpeg")
    entries, total = _timeline(paths, exe)
    cues = collect_sfx(paths, entries, exe)
    if not cues:
        info("镜头表里没有 sfx 线索，只生成了素材库 audio/sfx/")
        return None
    info("音效 %d 条：%s" % (len(cues), "、".join(
        "%s@%.2fs(%s %.0fdB)" % (c["shot"], c["start"], c["kind"], c["gain_db"])
        for c in cues)))
    if not into:
        return None

    src = into if os.path.isabs(into) else os.path.join(paths["root"], into)
    if not os.path.exists(src):
        die("找不到要叠加的成片：" + src)
    dst = out or os.path.join(paths["out"], "final-sfx.mp4")
    if not os.path.isabs(dst):
        dst = os.path.join(paths["root"], dst)

    inputs = ["-i", src]
    parts = ["[0:a]aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo[base]"]
    labels = ["[base]"]
    for i, c in enumerate(cues):
        inputs += ["-i", c["path"]]
        ms = int(round(c["start"] * 1000))
        parts.append("[%d:a]aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo,"
                     "adelay=%d|%d,volume=%.4f[s%d]" % (i + 1, ms, ms, c["gain"], i))
        labels.append("[s%d]" % i)
    parts.append("%samix=inputs=%d:duration=first:normalize=0,"
                 "alimiter=limit=0.95:level=disabled,aresample=44100[a]"
                 % ("".join(labels), len(labels)))
    # 滤镜链长（几十条音效）会超 Windows 命令行长度限制 → 写文件
    fc_path = os.path.join(paths["out"], "_sfx_filter.txt")
    with open(fc_path, "w", encoding="utf-8") as f:
        f.write(";".join(parts))
    try:
        ff_run(exe, ["-y", "-loglevel", "error"] + inputs +
               ["-filter_complex_script", fc_path,
                "-map", "0:v", "-map", "[a]", "-c:v", "copy",
                "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", dst])
    finally:
        if os.path.exists(fc_path):
            os.remove(fc_path)
    info("已叠加音效 -> %s" % dst)
    return dst


def _clip_levels(exe, path, cache=None):
    """量一条片段原声的 (mean_volume, max_volume)，单位 dBFS。"""
    if cache is not None and path in cache:
        return cache[path]
    res = (None, None)
    try:
        r = subprocess.run([exe, "-hide_banner", "-i", path, "-af", "volumedetect",
                            "-f", "null", "-"], capture_output=True, timeout=FF_TIMEOUT)
        txt = r.stderr.decode("utf8", "ignore")
        m = re.search(r"mean_volume:\s*(-?[\d.]+)", txt)
        pk = re.search(r"max_volume:\s*(-?[\d.]+)", txt)
        res = (float(m.group(1)) if m else None,
               float(pk.group(1)) if pk else None)
    except Exception:
        pass
    if cache is not None:
        cache[path] = res
    return res


def build_level_chain(entries, exe, cache, target_line=-20.0, target_amb=-26.0,
                      peak_cap=2.0, max_gain=18.0):
    """🔴 把逐镜原声的电平拉齐（ep09 事故，2026-10-27）。

    ### 为什么必须做
    每个片段是模型**独立生成**的，原声音量互不相干。ep09 实测 31 镜：
        mean_volume 从 -49.4 dB（豆浆盆特写，几乎无声）
                   到 -13.4 dB（磨浆，环境音很响）—— **跨度 36 dB**
    直接 concat 拼起来，听感就是「忽大忽小」。用户原话：「好难听啊」。

    配乐还叠加一层：每镜 bgm 值 0.20~0.32 各不相同，段间切换又加一层起伏。

    ### 做法
    按镜头时间区间分段设增益：volume=XdB:enable='between(t,a,b)'。

    - 有台词的镜 → target_line（人声是主角，对齐到 -20）
    - 无台词的镜 → target_amb（略低，保留安静镜头的呼吸感）
    - **峰值保护**：增益不能把 max_volume 顶到 peak_cap 以上，否则削波
    - **增益上限** max_gain：避免把极轻镜的底噪放大成嘶声
    """
    chain, stats = [], []
    for e in entries:
        sid = e["shot"]["id"]
        a0 = e["start"]
        b0 = a0 + e["duration"]
        mean, peak = _clip_levels(exe, e["clip"], cache)
        if mean is None:
            continue
        has_line = bool((e["shot"].get("line") or "").strip())
        target = target_line if has_line else target_amb
        gain = target - mean
        if peak is not None:
            gain = min(gain, peak_cap - peak)
        gain = max(-20.0, min(gain, max_gain))
        chain.append("volume=%.2fdB:enable='between(t,%.3f,%.3f)'" % (gain, a0, b0))
        stats.append((sid, mean, gain))
    return chain, stats


def _clip_mean_db(exe, path, cache=None):
    """量一条片段原声的平均电平（dBFS）。用来判断模型是不是自己念了台词。

    视频模型（尤其是给「她说了一句话」这种提示词时）会自己生成英文人声，
    纯环境镜通常 mean 在 -40 以下，带人声的一般 -32 以上。
    """
    if cache is not None and path in cache:
        return cache[path]
    lvl = None
    try:
        r = subprocess.run([exe, "-hide_banner", "-i", path, "-af", "volumedetect",
                            "-f", "null", "-"], capture_output=True, timeout=FF_TIMEOUT)
        txt = r.stderr.decode("utf8", "ignore")
        m = re.search(r"mean_volume:\s*(-?[\d.]+)", txt)
        if m:
            lvl = float(m.group(1))
    except Exception:
        lvl = None
    if cache is not None:
        cache[path] = lvl
    return lvl


def do_assemble(cfg, paths, use_subs=False, use_voice=False, transition=None, tighten=True,
                crop_bottom=0, native_voice=False, out_name=None):
    exe = have_ffmpeg(cfg)
    if not exe:
        die("找不到 ffmpeg（装 imageio-ffmpeg 或配置 ffmpeg 路径）")
    shots = load_json(paths["shots"])["shots"]

    entries = []
    t = 0.0
    for shot in shots:
        p = os.path.join(paths["clips"], shot["id"] + ".mp4")
        if not os.path.exists(p):
            info("缺少片段: " + shot["id"])
            continue
        d = ff_duration(p, exe)
        entries.append({"shot": shot, "clip": p, "duration": d, "start": t})
        t += d
    if not entries:
        die("没有任何片段")
    if tighten:
        n = _tighten_entries(cfg, paths, entries, exe)
        if n:
            info("已收紧 %d 段（砍掉口播前的空等）" % n)
    total = sum(e["duration"] for e in entries)
    info("共 %d 段，总时长 %.2f 秒" % (len(entries), total))

    has_audio = [ff_has_audio(e["clip"], exe) for e in entries]
    mixed = any(has_audio) and not all(has_audio)
    work = [e["clip"] for e in entries]
    if mixed:
        norm_dir = os.path.join(paths["out"], "_norm")
        os.makedirs(norm_dir, exist_ok=True)
        for i, (c, h) in enumerate(zip(work, has_audio)):
            if h:
                continue
            dst = os.path.join(norm_dir, "n%02d.mp4" % i)
            ff_run(exe, ["-y", "-loglevel", "error", "-i", c,
                         "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
                         "-shortest", "-map", "0:v", "-map", "1:a",
                         "-c:v", "copy", "-c:a", "aac", "-b:a", "128k", dst])
            work[i] = dst

    tmp_list = os.path.join(paths["out"], "_concat.txt")
    with open(tmp_list, "w", encoding="utf-8") as f:
        for c in work:
            f.write("file '%s'\n" % c.replace("\\", "/"))

    video_only = os.path.join(paths["out"], "_video_only.mp4")
    kind, tdur = _parse_transition(transition)

    # 逐段转场：镜头表里 shot["x"] = {"kind": "fade", "dur": 0.8} 表示「进入本镜时」
    # 用什么转场；没写就是硬切（实现为 0.04s 极短叠化，肉眼不可见）。
    trans, kinds = [0.0], ["none"]
    for i, e in enumerate(entries):
        if i == 0:
            continue
        x = e["shot"].get("x") or {}
        k = (x.get("kind") or kind or "cut").strip()
        if k in ("", "cut", "none"):
            # 硬切也走 0.1s 极短叠化：xfade 不支持短于一帧的时长，否则整条链会断
            d = 0.1
            k = "fade"
        else:
            d = float(x.get("dur", tdur if kind else 0.6))
        d = max(0.1, min(d, 0.4 * min(entries[i - 1]["duration"], e["duration"])))
        trans.append(d)
        kinds.append(k)

    if any(t > 0.05 for t in trans[1:]) and len(work) > 1:
        all_audio = all(has_audio)
        info("逐段转场 %d 处叠化，合计 %.1fs（音频同步交叉淡化）"
             % (sum(1 for t in trans[1:] if t > 0.05), sum(trans[1:])))
        # xfade 要求各段帧率/尺寸/像素格式一致，先统一
        # 尺寸按"出现次数最多的那个"当基准（混用 flash / 付费模型时会出现 704 与 720 并存）
        sizes = [ff_size(c, exe) for c in work]
        sizes = [s for s in sizes if s]
        canon = None
        if sizes:
            canon = max(set(sizes), key=lambda s: (sizes.count(s), s[0]))
        tr_dir = os.path.join(paths["out"], "_tr")
        os.makedirs(tr_dir, exist_ok=True)
        for i, c in enumerate(work):
            dst = os.path.join(tr_dir, "t%02d.mp4" % i)
            if canon:
                vf = ("scale=%d:%d:force_original_aspect_ratio=increase,"
                      "crop=%d:%d,setsar=1" % (canon[0], canon[1], canon[0], canon[1]))
            else:
                vf = "scale=trunc(iw/2)*2:trunc(ih/2)*2,setsar=1"
            ff_run(exe, ["-y", "-loglevel", "error", "-i", c, "-r", "24",
                         "-vf", vf,
                         "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                         "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k",
                         "-movflags", "+faststart", dst])
            work[i] = dst
            entries[i]["duration"] = ff_duration(dst, exe)
        real_len = _xfade_chain(exe, work, [e["duration"] for e in entries], trans, kinds, video_only,
                                with_audio=all_audio, crop_bottom=crop_bottom)
        # 每段的起点 = 它在 xfade 链里的实际起点。
        # 🔴 必须跟 _xfade_chain 里的 offset 算法一致（offset = L - d - 一帧），
        #    否则字幕/音效的时间轴会和画面对不上（差几帧到零点几秒）。
        starts = [0.0]
        L = float(entries[0]["duration"])
        for i in range(1, len(entries)):
            off = max(0.0, L - trans[i] - 1.0 / 24.0)
            starts.append(off)
            L = off + float(entries[i]["duration"])
        for e, s in zip(entries, starts):
            e["start"] = s
        total = real_len if real_len else (sum(e["duration"] for e in entries) - sum(trans[1:]))
        info("转场后总时长 %.2f 秒（原 %.2f）" % (total, sum(e["duration"] for e in entries)))
        if not all_audio:
            has_audio = [False] * len(entries)
            mixed = False
    else:
        ff_run(exe, ["-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", tmp_list,
                     "-c", "copy", video_only])

    # 配音：有台词就自动补 TTS
    vo_map = []
    if use_voice and any((e["shot"].get("line") or "").strip() for e in entries):
        vo_dir = os.path.join(paths["audio"], "vo")
        # 只给 shot.tts=true 的镜头补 TTS（如 VO 旁白镜），不把全部对白重配一遍
        need = [e for e in entries if e["shot"].get("tts")
                and (e["shot"].get("line") or "").strip()
                and not os.path.exists(os.path.join(vo_dir, e["shot"]["id"] + ".mp3"))]
        if need:
            do_voice(cfg, paths, only=set(e["shot"]["id"] for e in need))
        for e in entries:
            if not (e["shot"].get("line") or "").strip():
                continue
            p = os.path.join(vo_dir, e["shot"]["id"] + ".mp3")
            if os.path.exists(p):
                vo_map.append((e["start"], p))

    # 输入：0=视频，1=配乐（可选），2=静音床，3..=配音
    bgm = os.path.join(paths["audio"], "bgm.mp3")
    try:
        pconf = load_json(os.path.join(paths["root"], "project.json")) or {}
    except Exception:
        pconf = {}
    if pconf.get("bgm_file"):
        for cand in (os.path.join(paths["audio"], "music", pconf["bgm_file"]),
                     os.path.join(paths["audio"], pconf["bgm_file"])):
            if os.path.exists(cand):
                bgm = cand
                info("配乐：%s（project.json bgm_file）" % os.path.basename(cand))
                break
    inputs = ["-i", video_only]
    idx = 1
    bgm_idx = None
    if os.path.exists(bgm):
        # 曲比片短就循环铺满，避免结尾突然没音乐
        try:
            bd = ff_duration(bgm, exe)
        except Exception:
            bd = 0.0
        if bd and bd < total - 0.5:
            info("配乐只有 %.0fs，循环铺满整片" % bd)
            inputs += ["-stream_loop", "-1", "-i", bgm]
        else:
            inputs += ["-i", bgm]
        bgm_idx = idx
        idx += 1
    bed_idx = idx
    inputs += ["-f", "lavfi", "-t", "%.3f" % (total + 0.5), "-i", "anullsrc=r=44100:cl=stereo"]
    idx += 1
    vo_inputs = []
    for start, p in vo_map:
        inputs += ["-i", p]
        vo_inputs.append((idx, start))
        idx += 1
    sfx_cues = collect_sfx(paths, entries, exe)
    sfx_inputs = []
    for c in sfx_cues:
        inputs += ["-i", c["path"]]
        sfx_inputs.append((idx, c))
        idx += 1

    parts = []
    labels = []
    mute_cache = {}
    parts.append("[%d:a]volume=0[bed]" % bed_idx)
    labels.append("[bed]")
    if any(has_audio) or mixed:
        # 只有叠加配乐/TTS 时才压低原声；否则保持原声（模型自己的台词都在这条轨里）
        # 注意：台词本身就在这条轨上，压很了会把人声一起压小，所以有配乐时只降 ~1.7dB
        line_shots = [e for e in entries if (e["shot"].get("line") or "").strip()]
        tts_full = bool(vo_map) and all(
            os.path.exists(os.path.join(paths["audio"], "vo", e["shot"]["id"] + ".mp3"))
            for e in line_shots)
        # 🔴 原声模式（--native-voice）：不用 TTS，模型自己念的台词就是正片声音。
        #     这时原声是**主角**，音量给足（1.0），配乐要给它让路。
        if native_voice:
            amb_vol = 1.0
            # 🔴 逐镜拉齐原声（ep09：31 镜跨度 36 dB，拼起来忽大忽小）
            _lvl_chain, _lvl_stats = build_level_chain(entries, exe, mute_cache)
        else:
            amb_vol = 0.22 if tts_full else (0.82 if bgm_idx is not None else 1.0)
            _lvl_chain, _lvl_stats = [], []
        # 双人对白集：模型在「角色开口说话」的镜头里会**自己念中文台词**（ep01/ep02/ep03 实测确认）。
        # TTS 模式下会把这些镜的原声压到 0.10，避免跟 TTS 撞声；
        # 原声模式（--native-voice）下不压，一镜都不静音。
        # project.json audio.mute_native_on_dialogue=false 可关。
        if native_voice and _lvl_chain:
            amb_chain = "[0:a]" + ",".join(_lvl_chain)
            info("原声逐镜拉齐 %d 镜（增益 %.1f ~ %.1f dB，有台词对 -20、无台词对 -26）"
                 % (len(_lvl_stats), min(x[2] for x in _lvl_stats),
                    max(x[2] for x in _lvl_stats)))
        else:
            amb_chain = "[0:a]volume=%.2f" % amb_vol
        mute_on_dlg = True
        try:
            mute_on_dlg = (pconf.get("audio") or {}).get("mute_native_on_dialogue", True)
        except Exception:
            pass
        muted = []
        # 🔴 原声模式：模型自己念的台词就是正片声音，一镜都不能静音。
        if tts_full and mute_on_dlg and not native_voice:
            for e in entries:
                sid = e["shot"]["id"]
                if not (e["shot"].get("line") or "").strip():
                    continue
                if not os.path.exists(os.path.join(paths["audio"], "vo", sid + ".mp3")):
                    continue
                # 只有「原声里真的有人声」才压；纯环境镜（安静的房间、空镜）保留底噪，
                # 否则整片变成一条一条的真空，比英文更难听。
                lvl = _clip_mean_db(exe, e["clip"], mute_cache)
                if lvl is None or lvl < -33:
                    continue
                a0 = e["start"]
                b0 = e["start"] + e["duration"]
                amb_chain += ",volume=0.10:enable='between(t,%.3f,%.3f)'" % (a0, b0)
                muted.append("%s(%.0fdB)" % (sid, lvl))
        if muted:
            info("压低原声 %d 镜（有台词，已配 TTS）：%s" % (len(muted), "、".join(muted)))
        parts.append(amb_chain + "[amb]")
        labels.append("[amb]")
    if bgm_idx is not None:
        if native_voice:
            # 🔴 原声模式：配乐**全片固定一个音量**，首尾各淡一点。
            #    ep09 原来是逐镜 0.20~0.32 分段跳，段间还有淡入淡出，
            #    叠在原声的 36 dB 波动上，听感就是「忽大忽小 / 好难听」。
            #    固定 0.26 ≈ 比拉齐后的原声低 10 dB，只做氛围，不抢人声。
            # 再加一道轻度压缩：音乐本身的动态常有 10-14 dB（ep10 实测 12.7），
            # 用户会觉得「忽大忽小」。压到 6-8 dB，只留乐句起伏，不留音量跳。
            parts.append("[%d:a]atrim=0:%.3f,apad,"
                         "aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo,"
                         "volume=0.26,"
                         "acompressor=threshold=-22dB:ratio=2.5:attack=25:release=400,"
                         "afade=t=in:st=0:d=2.0,"
                         "afade=t=out:st=%.2f:d=2.5[musv]"
                         % (bgm_idx, total, max(0.0, total - 2.5)))
            labels.append("[musv]")
            info("配乐：全片固定 0.26，首尾淡入淡出（不再逐镜跳音量）")
        else:
            chain = build_bgm_chain(bgm_idx, entries, total)
            if chain:
                segs = _bgm_segments(entries)
                info("配乐分段：%d 段，音量 %s" % (
                    len(segs),
                    " / ".join("%.2fs起%.2f" % (s["start"], s["v"]) for s in segs)))
                parts.extend(chain)
            else:
                parts.append("[%d:a]atrim=0:%.3f,apad,volume=0.85[mus]" % (bgm_idx, total))
            labels.append("[mus]")
    vol = float((cfg.get("voices") or {}).get("volume", 1.6))
    for i, (vi, start) in enumerate(vo_inputs):
        ms = int(round((start + 0.3) * 1000))
        parts.append("[%d:a]adelay=%d|%d,volume=%.2f[v%d]" % (vi, ms, ms, vol, i))
        labels.append("[v%d]" % i)
    for i, (si, c) in enumerate(sfx_inputs):
        ms = int(round(c["start"] * 1000))
        parts.append("[%d:a]aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo,"
                     "adelay=%d|%d,volume=%.4f[s%d]" % (si, ms, ms, c["gain"], i))
        labels.append("[s%d]" % i)
    if sfx_cues:
        info("音效 %d 条：%s" % (len(sfx_cues), "、".join(
            "%s+%.2fs %s %.0fdB" % (c["shot"], c["start"] - next(
                e["start"] for e in entries if e["shot"]["id"] == c["shot"]),
                c["kind"], c["gain_db"]) for c in sfx_cues)))

    if len(labels) > 1:
        parts.append("%samix=inputs=%d:duration=first:normalize=0,"
                     "acompressor=threshold=-18dB:ratio=2:attack=15:release=250,"
                     "alimiter=limit=0.9:level=disabled,aresample=44100[a]"
                     % ("".join(labels), len(labels)))
        audio_map = "[a]"
    else:
        audio_map = "[bed]"

    sub_path = None
    subs_override = os.path.join(paths["out"], "_subs_override.ass")
    # 🔴 外部字幕必须最高优先级。VAD 逐镜只取「最长的一段」人声，
    #    一镜多句会漏句、时间轴还会串到相邻镜（ep19 实测：15 句只出 9 条，
    #    S18/S22 整镜没字幕，S23 的台词落在 S22 的时间段）。
    #    按全片真实人声逐句排好的 _subs_override.ass 优先于所有自动对齐。
    if use_subs and os.path.exists(subs_override):
        sub_path = subs_override
        info("字幕使用外部文件 _subs_override.ass（%d 行）"
             % sum(1 for l in open(subs_override, encoding="utf-8")
                   if l.startswith("Dialogue:")))
    elif use_subs and native_voice:
        # 🔴 原声模式：字幕必须对齐**模型原声**的人声位置，跟 TTS 时间轴没关系。
        #     镜头表里的 subs.t 是按 TTS 排的，直接用会整体错位。
        #     做法：VAD 逐镜测原声人声区间 → 字幕贴上去；
        #     模型没出声的镜（比如只有笑声）就退回镜头表里的 subs.t。
        timed = []
        for e in entries:
            sid = e["shot"]["id"]
            line = (e["shot"].get("line") or "").strip()
            if not line:
                continue
            segs = detect_speech(cfg, e["clip"], exe) if ff_has_audio(e["clip"], exe) else []
            if segs:
                merged = [list(segs[0])]
                for a, b in segs[1:]:
                    if a - merged[-1][1] < 0.6:
                        merged[-1][1] = b
                    else:
                        merged.append([a, b])
                a, b = max(merged, key=lambda x: x[1] - x[0])
                start = e["start"] + max(0.0, a - 0.15)
                end = min(e["start"] + e["duration"] - 0.05, e["start"] + b + 0.45)
                timed.append((e["shot"], start, end, e["start"], e["duration"]))
                info("%s 原声人声 %.2f-%.2fs，字幕已对齐" % (sid, a, b))
            else:
                subs = e["shot"].get("subs") or []
                if subs:
                    s0 = float(subs[0].get("t", 0.0))
                    d0 = float(subs[0].get("d", 2.0))
                    timed.append((e["shot"], e["start"] + s0, e["start"] + s0 + d0))
                    info("%s 原声无人声，字幕用镜头表时间轴" % sid)
                else:
                    info("%s 原声无人声且无字幕时间轴，跳过" % sid)
        if timed:
            sub_path = write_subs(cfg, paths, timed)
    elif use_subs and any(e["shot"].get("subs") for e in entries):
        # 镜头表里写了逐句字幕：按时间轴自动生成，长句自动切成两条单排
        sub_path = write_shot_subs(paths, entries,
                                   margin_v=max(60, 150 - int(crop_bottom or 0)))
        if sub_path:
            n = sum(1 for l in open(sub_path, encoding="utf-8") if l.startswith("Dialogue:"))
            info("字幕：按镜头表逐句生成 %d 条（时间轴已跟转场重排）" % n)
    elif use_subs:
        timed = []
        for e in entries:
            sid = e["shot"]["id"]
            line = (e["shot"].get("line") or "").strip()
            if not line:
                continue
            vo_p = os.path.join(paths["audio"], "vo", sid + ".mp3")
            if use_voice and os.path.exists(vo_p):
                d = ff_duration(vo_p, exe)
                start = e["start"] + 0.3
                end = min(e["start"] + e["duration"] - 0.1, start + d + 0.4)
                timed.append((e["shot"], start, end, e["start"], e["duration"]))
            elif ff_has_audio(e["clip"], exe):
                segs = detect_speech(cfg, e["clip"], exe)
                if segs:
                    merged = [list(segs[0])]
                    for a, b in segs[1:]:
                        if a - merged[-1][1] < 0.6:
                            merged[-1][1] = b
                        else:
                            merged.append([a, b])
                    a, b = max(merged, key=lambda x: x[1] - x[0])
                    start = e["start"] + max(0.0, a - 0.15)
                    end = min(e["start"] + e["duration"] - 0.05, e["start"] + b + 0.45)
                    timed.append((e["shot"], start, end, e["start"], e["duration"]))
                    info("%s 人声 %.2f-%.2fs，字幕已对齐" % (sid, a, b))
                else:
                    info("%s 未检测到人声，跳过字幕" % sid)
        if timed:
            sub_path = write_subs(cfg, paths, timed)
    if sub_path:
        # 用真实文件名（外部覆盖时是 _subs_override.ass），否则滤镜会烧到旧字幕
        parts.append("[0:v]ass=%s[vout]" % os.path.basename(sub_path))

    final = os.path.join(paths["out"], (out_name or "final.mp4"))
    out_base = os.path.basename(final)

    def render(burn):
        # 滤镜图很长（51 镜 = 50+ 个配音/音效输入 + 36 段配乐），
        # 直接放在命令行里会撞 Windows 的命令行长度上限（WinError 206）。
        # 写成文件用 -filter_complex_script 传入，长度无限制。
        fc_path = os.path.join(paths["out"], "_filter.txt")
        with open(fc_path, "w", encoding="utf-8") as f:
            f.write(";".join(parts))
        cmd = ["-y", "-loglevel", "error"] + inputs + ["-filter_complex_script", fc_path,
                                                       "-map", "[vout]" if burn else "0:v",
                                                       "-map", audio_map]
        if burn:
            cmd += ["-c:v", "libx264", "-crf", "20", "-preset", "veryfast", "-pix_fmt", "yuv420p"]
        else:
            cmd += ["-c:v", "copy"]
        cmd += ["-c:a", "aac", "-b:a", "192k", "-shortest", "-movflags", "+faststart", out_base]
        try:
            ff_run(exe, cmd, cwd=paths["out"])
        finally:
            if os.path.exists(fc_path):
                os.remove(fc_path)

    if sub_path:
        try:
            render(True)
        except SystemExit as e:
            # 🔴 原来这里只 warn 一句「可能是字体问题」，把真实报错全吞了，
            #    排查时完全看不到原因（ep22_cut 实测踩到）。
            #    现在把 ffmpeg 的原始错误打出来。
            warn("字幕烧制失败，改为无字幕输出。原始错误：%s" % str(e)[:900])
            # 去掉 ass 滤镜重试。
            # 注意：video_only 等中间产物这时已被删掉（见下面的清理），
            # 所以要先把它们重新生成出来，否则重试必然失败。
            parts[:] = [p for p in parts if "[vout]" not in p]
            if not os.path.exists(video_only):
                _xfade_chain(exe, work, [e["duration"] for e in entries], trans, kinds,
                             video_only, with_audio=all_audio, crop_bottom=crop_bottom)
            render(False)
    else:
        render(False)

    for p in (video_only, tmp_list):
        if os.path.exists(p):
            os.remove(p)
    norm_dir = os.path.join(paths["out"], "_norm")
    if os.path.isdir(norm_dir):
        shutil.rmtree(norm_dir, ignore_errors=True)
    normalize_loudness(final, exe)
    # 🔴 成片时长自检：ffmpeg 有些滤镜失败是**静默**的（退出码 0，但输出只剩一段）。
    #    ep03 实测踩过：10 段 xfade 拼出来只有 7.33 秒，日志还报「转场后总时长 57.96 秒」，
    #    不自己量一下就会把 7 秒的废片当正片交付。
    real = ff_duration(final, exe)
    if total > 1.0 and real < total * 0.85:
        die("成片时长异常：应为 %.1fs，实际只有 %.1fs（%.0f%%）。"
            "多半是 xfade/滤镜链静默截断了，检查各片段尺寸帧率是否一致。" % (total, real, real / total * 100))
    info("成片 -> out/%s  (%.1f MB, %.1fs)" % (out_base, os.path.getsize(final) / 1e6, real or total))
    return final


def cmd_assemble(args):
    cfg, paths = load_project(args.dir)
    do_assemble(cfg, paths, use_subs=args.subs, use_voice=args.voice,
                transition=getattr(args, "transition", None),
                tighten=not getattr(args, "no_tighten", False),
                crop_bottom=int(getattr(args, "crop_bottom", 0) or 0),
                native_voice=bool(getattr(args, "native_voice", False)),
                out_name=getattr(args, "out", None))


def cmd_seam(args):
    cfg, paths = load_project(args.dir)
    do_seam(cfg, paths, window=args.window)


def cmd_sfx(args):
    cfg, paths = load_project(args.dir)
    do_sfx(cfg, paths, into=args.into, out=args.out)


def _gray_thumb(path, exe, w=48, h=80):
    """把一帧缩成很小的灰度图，用来粗算两帧差多少（不依赖 numpy）。"""
    tmp = path + ".thumb.ppm"
    try:
        ff_run(exe, ["-y", "-loglevel", "error", "-i", path, "-frames:v", "1",
                     "-vf", "scale=%d:%d,format=gray" % (w, h), tmp])
    except SystemExit:
        return None
    try:
        with open(tmp, "rb") as f:
            data = f.read()
    finally:
        try:
            os.remove(tmp)
        except Exception:
            pass
    # 跳过 ppm 头（P5...\n）
    i = 0
    nl = 0
    while i < len(data) and nl < 3:
        if data[i:i+1] == b"\n":
            nl += 1
        i += 1
    return data[i:i + w * h]


def do_chain(cfg, paths, apply=False, max_tail_run=3, allow_faces=False):
    """自动给镜头配对「首尾帧接力」，消灭分镜跳跃。

    🔴🔴 v2.0.0（用户拍板的铁律，改掉了旧规矩）：

        **首尾帧只用于「没有人物」的镜头。有人物的镜头一律单帧驱动。**

        > 用户原话：「镜头语言，是为了表达出更好更顺畅且没有人物的才需要用首尾帧。」

        为什么（ep10 实测）：人物镜挂 tail_frame=next，等于要求模型把本镜结尾
        **收敛到下一镜的人物构图**。两个首帧里人物的姿态、朝向、手的位置都不一样，
        模型只能插值 —— 于是段尾出现「人物没演完就往下一镜漂」「车把歪」「手多出来」。
        观众看到的就是「东西乱飞 / 动作怪」。

        而没有人物可漂的镜头（空镜、道具特写、风景、做菜手部特写），
        桥接纯粹赚到运镜的顺，一点风险都没有。

        **人物镜怎么保证顺畅？靠剪辑本身：同场景、同机位、动作接动作、视线接视线。
        不靠首尾帧硬钉。**

    两种模式（都只作用于无人物镜）：

    ① **尾帧截图接力**（link=prev，无脸特写专用）
       连续 no_faces=True 的镜组（做菜六连、挖掘特写等），第 2 镜起把
       **上一镜视频的尾帧**抽出来当自己的首帧——动作真正接续，不是重新构图。
       画面里没有脸，不存在「尾帧连传把脸带漂移」的风险，所以允许连传多段。

    ② **尾帧桥接**（tail_frame=next）
       🔴 默认**关闭**。只有显式加 `--allow-faces` 才允许给人物镜配对，
       而且必须先用 `seam` 量过、确认没有漂移才用。这是应急口子，不是常规手段。
       原来无人物镜组收尾时挂一个 tail_frame（落点是后面的人物镜首帧）——
       这个保留：挂的是无脸镜，没有脸可漂，只是让镜头切回人物时构图不跳。
    """
    exe = have_ffmpeg(cfg)
    shots = load_json(paths["shots"])["shots"]
    n = len(shots)
    plan = []          # [(sid, 字段, 值, 模式, 理由)]

    def usable(idx):
        s = shots[idx]
        return not s.get("reuse") and not s.get("recall")

    # ---------- ① 无脸特写连续镜组 → link=prev 连传 ----------
    i = 0
    while i < n:
        if usable(i) and shots[i].get("no_faces"):
            j = i
            while j + 1 < n and usable(j + 1) and shots[j + 1].get("no_faces"):
                j += 1
            run = j - i + 1
            if run >= 2:
                for k in range(i + 1, j + 1):
                    sid = shots[k]["id"]
                    if (shots[k].get("link") or "").strip().lower() in ("prev", "tail", "prev-tail", "prev_tail"):
                        continue
                    plan.append((sid, "link", "prev", "尾帧截图接力",
                                 "无脸特写连传（%s→%s，共 %d 镜）：上一镜尾帧直接当本镜首帧，动作真接续"
                                 % (shots[k - 1]["id"], sid, run)))
                # 链尾镜：如果下一镜有人物且同场景，把整组收在下一镜构图上
                if j + 1 < n and usable(j + 1):
                    nxt = shots[j + 1]
                    if not nxt.get("no_faces") and (nxt.get("scene") or {}).get("id") == (shots[j].get("scene") or {}).get("id"):
                        if not shots[j].get("tail_frame"):
                            plan.append((shots[j]["id"], "tail_frame", "next", "尾帧桥接",
                                         "特写链的收尾镜：落点钉在 %s 的首帧上，特写段切回人物镜头时零跳" % nxt["id"]))
            i = j + 1
        else:
            i += 1

    # ---------- ② 有人物的同场景相邻镜 → tail_frame=next ----------
    # 🔴 v2.0.0：**默认关闭**。首尾帧只给无人物镜头用（见 docstring）。
    #    要开必须显式 --allow-faces，且开之前先用 seam 量过。
    if not allow_faces:
        info("首尾帧只给无人物镜用（v2.0.0 铁律），人物镜一律单帧驱动 —— 已跳过人物镜配对")
    # 🔴 连续桥接要设上限（--tail-run，默认 3）：每一镜都挂尾帧，意味着每一镜的
    #    结尾都在向下一镜构图收敛。连挂太多镜，中间几镜会出现「人物没演完就往
    #    下一镜漂」的观感。同场景内连挂 N 镜就停一次，让下一镜自然呼吸。
    tail_run = 0
    for k in range(n - 1):
        a, b = shots[k], shots[k + 1]
        # 🔴 v2.0.0：没人物的镜才允许走首尾帧桥接
        if not allow_faces:
            tail_run = 0
            continue
        if not usable(k) or not usable(k + 1):
            tail_run = 0
            continue
        if a.get("no_faces") or b.get("no_faces"):
            tail_run = 0
            continue                      # 特写镜归模式①管
        if a.get("link"):
            tail_run = 0
            continue                      # 已在接力链里，不叠加
        if a.get("tail_frame"):
            tail_run += 1
            continue                      # 已配过，幂等（仍计数，防超限）
        if (a.get("scene") or {}).get("id") != (b.get("scene") or {}).get("id"):
            tail_run = 0
            continue                      # 跨场景必然切换，桥接没意义
        if tail_run >= max_tail_run:
            tail_run = 0
            continue                      # 连挂达到上限，这一镜放松
        # 🔴 容错（v2.0.0，借鉴 PRINTFILM 的 previous_usable_shot）：
        #    tail_frame 的落点靠「下一镜的首帧图」。如果下一镜还没出图/生成失败，
        #    这里配了也是空指向 —— 生成时静默跳过，剪辑点上还是硬跳。
        #    所以缺图就不配，让这一处自然放松，而不是留一条断链。
        nb_frame = os.path.join(paths["frames"], b["id"] + ".jpg")
        if not os.path.exists(nb_frame):
            tail_run = 0
            warn("%s→%s 跳过尾帧桥接：%s 还没有首帧图" % (a["id"], b["id"], b["id"]))
            continue
        plan.append((a["id"], "tail_frame", "next", "尾帧桥接",
                     "同场景相邻（%s→%s，%s）：把 %s 的首帧钉成本镜尾帧，剪辑点零跳变"
                     % (a["id"], b["id"], (a.get("scene") or {}).get("id"), b["id"])))
        tail_run += 1

    if not plan:
        info("没有需要配对的镜头（可能都已是特写链或跨场景）")
        return []
    print("")
    print("── 首尾帧接力配对方案（%d 处）──" % len(plan))
    print("%-6s %-12s %-6s %-10s %s" % ("镜", "字段", "值", "模式", "理由"))
    for sid, field, val, mode, why in plan:
        print("%-6s %-12s %-6s %-10s %s" % (sid, field, val, mode, why))
    print("")
    print("效果：模式①的镜头入点接上一镜尾帧（动作真接续）；模式②的镜头落点 = 下一镜首帧（剪辑点零跳）。")
    print("生成后跑 `ac.py seam %s` 量接缝差值验收（<35 顺，>=60 是硬跳）。" % paths["root"])
    if not apply:
        print("")
        print("以上是预览。加 --apply 写回 shots.json。")
        return plan

    by_id = {s["id"]: s for s in shots}
    for sid, field, val, _mode, _why in plan:
        by_id[sid][field] = val
    story = load_json(paths["shots"])
    story["shots"] = shots
    save_json(paths["shots"], story)
    info("已写回 %d 处配对 → script/shots.json" % len(plan))
    return plan


def cmd_retime(args):
    """按台词字数重算每镜时长（v2.0.0）。

    🔴 解决的问题：ep07 的 29 个有台词镜头，台词开口集中在 3.5-6.8 秒，
       前面全是无声动作，全片累计 100 多秒空等 —— 用户只说了「冗长」两个字。
       根因是 duration 凭感觉给 7-9 秒，没跟台词字数挂钩。

    规则：
      有台词 → 起势(--pad) + 台词时长 + 收尾(--tail)
      无台词 → 按画面信息量 3 / 4 / 6 秒
    """
    cfg, paths = load_project(args.dir)
    shots_path = paths["shots"]
    data = load_json(shots_path)
    shots = data.get("shots") or []
    cps = args.cps or NARRATION_CPS
    total_old = total_new = 0.0
    changed = 0

    # 节奏模板（可选）：只作用于「无台词镜」，按情绪段落给不同长度，
    # 比一律 3/4/6 秒更贴剪辑感。有台词镜仍按字数精确算。
    rhythm_w = None
    if getattr(args, "rhythm", None):
        preset = RHYTHM_PRESETS.get(args.rhythm)
        if not preset:
            die("未知节奏「%s」，可选：%s" % (args.rhythm, " / ".join(RHYTHM_PRESETS.keys())))
        rhythm_w = preset[0]
        info("节奏模板：%s —— %s" % (args.rhythm, preset[1]))
    v_idx = 0

    print("%-6s %8s %8s  %s" % ("镜头", "原时长", "建议", "依据"))
    for s in shots:
        sid = s.get("id")
        try:
            old = float(s.get("duration") or 0)
        except (TypeError, ValueError):
            old = 0.0
        lines = shot_lines(s)
        if lines:
            n_chars = shot_words(s)
            need = int(math.ceil(n_chars / float(cps))) + 1
            # 口径：镜头时长贴着台词走，pad/tail 只微调，不再叠加 1.8 秒
            new = round(max(2.0, need + (args.pad - 1.2) + (args.tail - 0.6)), 1)
            why = "台词 %d 字 → 口播 %gs" % (n_chars, need)
        elif rhythm_w:
            w = rhythm_w[v_idx % len(rhythm_w)]
            v_idx += 1
            new = float(max(2, min(7, w)))
            why = "无台词，%s 第 %d 拍 → %gs" % (args.rhythm, v_idx, new)
        else:
            new = float(estimate_visual_duration(s.get("action") or ""))
            why = "无台词，按画面 %d 字" % len(s.get("action") or "")
        total_old += old
        total_new += new
        mark = "" if abs(new - old) < 0.6 else ("  ↓ 砍 %.1fs" % (old - new) if new < old
                                                else "  ↑ 加 %.1fs" % (new - old))
        print("%-6s %7.1fs %7.1fs  %s%s" % (sid, old, new, why, mark))
        if abs(new - old) >= 0.6:
            changed += 1
        if args.apply:
            s["duration"] = new

    print("")
    print("原总长 %.1fs（%.1f 分钟）→ 建议 %.1fs（%.1f 分钟）｜改动 %d 镜"
          % (total_old, total_old / 60.0, total_new, total_new / 60.0, changed))
    if args.apply:
        save_json(shots_path, data)
        info("已写回 %s" % shots_path)
        warn("时长改了要重跑首帧/视频才会真正生效（已生成的片段不会自动变短）")
    else:
        info("预览模式，确认后加 --apply 写回")


def cmd_assemble_image(args):
    """image_text 档：静图 + 推拉运镜 + TTS 配音 + 字幕（v2.0.0）。

    🔴 借鉴 PRINTFILM 的 pipeline_mode 双档设计：
       full       = 图 + 视频模型 + 合成（贵、慢，但画面会动）
       image_text = 静图 + 推拉 + 配音 + 字幕（成本几十分之一，几分钟出片）

    用途：**先出静图版验证节奏和台词，对了再决定要不要花额度出视频版**。
    ep07 的教训是「44 个视频跑完才发现节奏冗长」，有了这一档就不用再赌。
    """
    cfg, paths = load_project(args.dir)
    shots = load_json(paths["shots"])["shots"]
    if not shots:
        die("没有镜头")
    missing = [s["id"] for s in shots
               if not os.path.exists(os.path.join(paths["frames"], s["id"] + ".jpg"))]
    if missing:
        die("这些镜头还没有首帧图：%s（先跑 ac.py frame）" % ", ".join(missing))

    exe = have_ffmpeg(cfg)
    # 🔴 兜底：某些 python 环境里没装 imageio_ffmpeg，have_ffmpeg 会返回 None，
    #    接下来的 subprocess 就会因为参数是 None 而崩（报 expected str, not NoneType）。
    if not exe:
        for cand in (r"C:\Users\fire0\.workbuddy\binaries\python\envs\default\Lib"
                     r"\site-packages\imageio_ffmpeg\binaries\ffmpeg-win-x86_64-v7.1.exe",):
            if os.path.exists(cand):
                exe = cand
                break
    if not exe:
        die("找不到 ffmpeg（装一下 imageio-ffmpeg，或把 ffmpeg 放进 PATH）")
    w, h = OUT_SIZE.get(cfg["agnes"].get("aspect_ratio", "9:16"), (720, 1080))
    fps = 24
    tmp = os.path.join(paths["out"], "_imgtmp")
    os.makedirs(tmp, exist_ok=True)

    # ① 配音（复用现有 do_voice；没装 edge-tts 就退化成纯画面版）
    info("生成配音 …")
    try:
        do_voice(cfg, paths, force=args.force, fit=True)
    except Exception as e:
        warn("配音失败（%s），继续出无声版" % str(e)[:80])

    # ② 每镜静图 → 推拉片段
    segs, timeline, t = [], [], 0.0
    for i, s in enumerate(shots):
        sid = s["id"]
        dur = float(s.get("duration") or 4)
        src = os.path.join(paths["frames"], sid + ".jpg")
        dst = os.path.join(tmp, sid + ".mp4")
        frames = max(2, int(dur * fps))
        # 奇偶交替推近/拉远，避免所有镜头一个方向显得呆
        if i % 2 == 0:
            z = "min(zoom+0.0011,1.12)"
        else:
            z = "if(eq(on,1),1.12,max(zoom-0.0011,1.0))"
        vf = ("scale=%d:%d,zoompan=z='%s':d=%d:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
              ":s=%dx%d,fps=%d,setsar=1" % (w * 2, h * 2, z, frames, w, h, fps))
        subprocess.run([exe, "-y", "-loop", "1", "-i", src, "-t", "%.2f" % dur,
                        "-vf", vf, "-c:v", "libx264", "-crf", "20", "-preset", "veryfast",
                        "-pix_fmt", "yuv420p", dst], capture_output=True, timeout=FF_TIMEOUT)
        if not os.path.exists(dst):
            warn("%s 推拉片段生成失败，跳过" % sid)
            continue
        segs.append(dst)
        timeline.append((s, t))
        t += dur

    if not segs:
        die("没有可用的静图片段")
    info("推拉片段 %d 个，总长 %.1fs" % (len(segs), t))

    # ③ 拼接（重编码，音轨稍后统一做）
    lst = os.path.join(tmp, "list.txt")
    with io.open(lst, "w", encoding="utf-8") as f:
        for p in segs:
            f.write("file '%s'\n" % p.replace("\\", "/").replace("'", r"'\''"))
    body = os.path.join(tmp, "body.mp4")
    subprocess.run([exe, "-y", "-f", "concat", "-safe", "0", "-i", lst,
                    "-c:v", "libx264", "-crf", "20", "-preset", "veryfast",
                    "-pix_fmt", "yuv420p", body], capture_output=True, timeout=FF_TIMEOUT)
    if not os.path.exists(body):
        die("拼接失败")

    # ④ 字幕
    sub_path = os.path.join(paths["out"], "_subs_image.ass")
    timed = []
    for s, st in timeline:
        line = (s.get("line") or "").strip()
        if not line:
            continue
        pad = 0.35
        timed.append((s, st + pad, st + float(s.get("duration") or 4) - 0.2))
    write_subs(cfg, paths, timed)
    src_ass = os.path.join(paths["out"], "_subs.ass")
    if os.path.exists(src_ass):
        shutil.copy2(src_ass, sub_path)

    # ⑤ 混音：按时间轴摆各镜配音 + 配乐垫底
    vo_dir = os.path.join(paths["audio"], "vo")
    inputs, filters, mix_labels = [], [], []
    idx = 1                       # 0 = body
    inputs += ["-i", body]
    for s, st in timeline:
        p = os.path.join(vo_dir, s["id"] + ".mp3")
        if not os.path.exists(p):
            continue
        ms = int(round(st * 1000))
        inputs += ["-i", p]
        filters.append("[%d:a]adelay=%d|%d,volume=1.0[v%d]" % (idx, ms, ms, idx))
        mix_labels.append("[v%d]" % idx)
        idx += 1
    bgm = os.path.join(paths["audio"], "bgm.mp3")
    has_bgm = os.path.exists(bgm)
    if has_bgm:
        inputs += ["-stream_loop", "-1", "-i", bgm]
        filters.append("[%d:a]volume=0.10,atrim=0:%.2f,afade=t=in:st=0:d=1.2,"
                       "afade=t=out:st=%.2f:d=1.5[bg]" % (idx, t, max(0, t - 1.5)))
        mix_labels.append("[bg]")

    out_mp4 = os.path.join(paths["out"], args.out or "final-image.mp4")
    if mix_labels:
        fc = ";".join(filters) + ";" + "".join(mix_labels) + \
             "amix=inputs=%d:duration=first:normalize=0,loudnorm=I=-16:TP=-1.5:LRA=11[a]" % len(mix_labels)
        cmd = [exe, "-y"] + inputs + ["-filter_complex", fc,
                                      "-map", "0:v", "-map", "[a]",
                                      "-c:v", "libx264", "-crf", "20", "-preset", "medium",
                                      "-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-ac", "2",
                                      "-movflags", "+faststart", out_mp4]
    else:
        cmd = [exe, "-y"] + inputs + ["-c:v", "copy", "-an", out_mp4]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=FF_TIMEOUT)

    # 烧字幕（ass 滤镜只认相对路径，cd 到 out 目录）
    if os.path.exists(sub_path):
        burned = os.path.join(paths["out"], "_img_burned.mp4")
        subprocess.run([exe, "-y", "-i", out_mp4,
                        "-vf", "ass=_subs_image.ass",
                        "-c:v", "libx264", "-crf", "20", "-preset", "medium",
                        "-c:a", "copy", burned], capture_output=True, cwd=paths["out"],
                       timeout=FF_TIMEOUT)
        if os.path.exists(burned):
            os.replace(burned, out_mp4)

    if os.path.exists(out_mp4):
        mb = os.path.getsize(out_mp4) / 1048576.0
        info("image_text 成片 -> %s（%.1f MB，%.1f 秒）" % (out_mp4, mb, t))
        info("成本约为 full 档的几十分之一；确认节奏没问题再跑 ac.py video 出动态版")
    else:
        die("合成失败：%s" % (r.stderr or "")[-300:])


def do_chain_prev_ref(cfg, paths, apply=False, max_link_run=2):
    """同场景连续镜 → link="prev-ref"：上一镜尾帧 + 角色脸 + 场景板重新生成下一镜首帧。

    与旧 link="prev" 的本质区别：
      prev      = 尾帧**硬拷贝**成首帧，一次出图都不调 → 没有身份/场景锚，
                  只能用在 no_faces 的无脸特写，人物镜一接就漂。
      prev-ref  = 尾帧当成**一张参考图**，与 face_ref（按机位挑角度）、道具图、
                  场景板一起送进出图接口重新生成首帧 → 动作接续、脸和房间都有锚。

    配对规则：同 scene.id 的相邻镜才配；跨场景、回忆/复用镜断开；
    同一组内连传不超过 max_link_run 段（默认 2，即最多三镜一组），
    组尾留一镜自然呼吸，避免逐镜累积误差。
    """
    data = load_json(paths["shots"])
    shots = data["shots"]
    plan = []
    run = 0
    for i, s in enumerate(shots):
        if i == 0 or s.get("reuse") or s.get("recall"):
            run = 0
            continue
        a = shots[i - 1]
        cur_link = (s.get("link") or "").strip().lower()
        same_scene = ((a.get("scene") or {}).get("id") or "") == ((s.get("scene") or {}).get("id") or "")
        ok = (same_scene and not a.get("reuse") and not a.get("recall")
              and run < max_link_run
              and cur_link in ("", LINK_REF_WORD))
        if not ok:
            run = 0
            continue
        plan.append((s["id"], a["id"], (s.get("scene") or {}).get("id") or ""))
        run += 1

    if not plan:
        info("没有可配 prev-ref 的同场景连续镜")
        return []
    print("")
    print("── 多图接力配对方案 · link=prev-ref（%d 处）──" % len(plan))
    print("%-6s %-8s %-14s %s" % ("本镜", "接上一镜", "场景", "说明"))
    for sid, prev_id, scene_id in plan:
        print("%-6s %-8s %-14s %s" % (sid, prev_id, scene_id,
              "尾帧 + 角色脸 + 场景板 → 重新生成首帧"))
    if not apply:
        info("预览模式（加 --apply 写回 shots.json）")
        return plan
    ids = {p[0] for p in plan}
    for s in shots:
        if s["id"] in ids:
            s["link"] = LINK_REF_WORD
    save_json(paths["shots"], data)
    info("已写入 %d 处 link=%s；之后按 frame → video 顺序跑即可（video 会自动等上一镜出片）"
         % (len(plan), LINK_REF_WORD))
    return plan


def cmd_chain(args):
    cfg, paths = load_project(args.dir)
    mode = (getattr(args, "mode", "") or "auto").strip().lower()
    if mode == "prev-ref":
        do_chain_prev_ref(cfg, paths, apply=args.apply,
                          max_link_run=getattr(args, "link_run", 2))
        return
    do_chain(cfg, paths, apply=args.apply, max_tail_run=args.tail_run,
             allow_faces=getattr(args, "allow_faces", False))


def do_seam(cfg, paths, window=0.4):
    """量相邻两镜的「接缝跳变」：上一镜最后一帧 vs 下一镜第一帧的灰度差。

    数值越小剪起来越顺；60 以上基本就是硬跳（换景/换光/换机位）。
    加了 tail_frame（尾帧桥接）的镜头，这个数会掉到个位数。
    """
    exe = have_ffmpeg(cfg)
    shots = load_json(paths["shots"])["shots"]
    rows = []
    for i in range(len(shots) - 1):
        a, b = shots[i], shots[i + 1]
        ca = os.path.join(paths["clips"], a["id"] + ".mp4")
        cb = os.path.join(paths["clips"], b["id"] + ".mp4")
        if not os.path.exists(ca):
            continue
        fa = os.path.join(paths["out"], "_seam_a.png")
        ff_run(exe, ["-y", "-loglevel", "error", "-sseof", "-%.2f" % window, "-i", ca,
                     "-frames:v", "1", fa])
        if os.path.exists(cb):
            fb = os.path.join(paths["out"], "_seam_b.png")
            ff_run(exe, ["-y", "-loglevel", "error", "-i", cb, "-frames:v", "1", fb])
        else:
            fb = os.path.join(paths["frames"], b["id"] + ".jpg")
            if not os.path.exists(fb):
                continue
        ta, tb = _gray_thumb(fa, exe), _gray_thumb(fb, exe)
        if not ta or not tb or len(ta) != len(tb):
            continue
        diff = sum(abs(x - y) for x, y in zip(ta, tb)) / float(len(ta))
        rows.append((a["id"], b["id"], diff, bool(b.get("tail_frame")), b.get("kind")))
    top = sorted(rows, key=lambda x: -x[2])[:6]
    if top:
        print("最跳的 6 处：")
        for a_id, b_id, d, bridged, kind in top:
            tag = "尾帧桥接" if bridged else ("回忆" if kind == "recall" else "")
            mark = " <<< 硬跳" if d >= 60 else (" < 轻微" if d >= 35 else "")
            print("  %s → %s  差值 %.1f%s %s" % (a_id, b_id, d, mark, tag))
        print("")
    print("接缝检查（上一镜末帧 vs 下一镜首帧，灰度差 0-255）")
    print("%-6s %-6s %6s  %s" % ("前", "后", "差值", "备注"))
    for a, b, d, bridged, kind in rows:
        tag = "尾帧桥接" if bridged else ("回忆" if kind == "recall" else "")
        mark = "  <<< 跳" if d >= 60 else ("  <" if d >= 35 else "")
        print("%-6s %-6s %6.1f  %s%s" % (a, b, d, tag, mark))
    if rows:
        avg = sum(r[2] for r in rows) / len(rows)
        worst = max(rows, key=lambda x: x[2])
        print("\n平均 %.1f，最跳的一处 %s→%s %.1f" % (avg, worst[0], worst[1], worst[2]))
    return rows


def do_audit(cfg, paths):
    """出一份成片审计报告：逐镜核对资产、时长、分辨率、音轨、人声，写 AUDIT.md / audit.json。"""
    exe = have_ffmpeg(cfg)
    shots = load_json(paths["shots"])["shots"]
    rows = []
    issues = []
    notes = []          # 提示（不是缺陷），不进问题计数

    # 🔴 出图通道回退复查（ep09 事故，2026-10-27）
    # 三条渠道全挂时脚本会自动回退 agnes 把活干完，但 agnes 和 gpt-image 画风不是一路：
    # 猫头变小、脸变尖、面罩发灰、比例失衡，整集从 Zootopia 卡通掉成照片写实。
    # ep09 就是 31 张全被静默回退，直到成片才发现、整集重做。
    _fb = os.path.join(paths["root"], "qa", "channel_fallback.json")
    if os.path.exists(_fb):
        _fbd = load_json(_fb, {}) or {}
        _n = int(_fbd.get("count") or 0)
        if _n:
            _tos = sorted({e.get("to") for e in _fbd.get("events", []) if e.get("to")})
            issues.append(
                "出图通道回退 %d 次（→ %s）：回退出的图与主通道画风不同（agnes 偏写实、"
                "角色一致性弱），必须逐张抽查画风" % (_n, "/".join(_tos) or "?"))

    total_planned = 0
    total_actual = 0.0
    image_count = 0

    for s in shots:
        sid = s["id"]
        planned = int(s.get("duration") or 0)
        total_planned += planned
        frame = os.path.join(paths["frames"], sid + ".jpg")
        scene = plate_for(paths, s, ignore_skip=True) or os.path.join(paths["scenes"], scene_key(s) + ".jpg")
        clip = os.path.join(paths["clips"], sid + ".mp4")
        rec = {
            "id": sid, "planned": planned,
            "scene": os.path.exists(scene), "frame": os.path.exists(frame),
            "clip": False, "actual": None, "res": "", "fps": "", "audio": False,
            "speech": [], "speaker": s.get("speaker") or "", "line": s.get("line") or "",
            "shot_size": s.get("shot_size") or "",
        }
        image_count += (1 if rec["scene"] else 0) + (1 if rec["frame"] else 0)
        is_recall = (s.get("kind") == "recall")
        # 回忆镜是从前几集剪出来的，本来就没有场景板/首帧，别报成缺失
        if not rec["scene"] and not is_recall:
            issues.append("%s 缺场景图" % sid)
        if not rec["frame"] and not is_recall:
            issues.append("%s 缺首帧" % sid)
        if os.path.exists(clip):
            rec["clip"] = True
            d = ff_duration(clip, exe)
            rec["actual"] = round(d, 2)
            total_actual += d
            p = ff_run(exe, ["-i", clip], check=False)
            txt = p.stderr.decode("utf-8", "ignore")
            m = re.search(r"(\d{2,5})x(\d{2,5})", txt)
            if m:
                rec["res"] = "%sx%s" % (m.group(1), m.group(2))
            m = re.search(r"([\d.]+) fps", txt)
            if m:
                rec["fps"] = m.group(1)
            rec["audio"] = "Audio:" in txt
            is_vo = (rec["speaker"] or "").upper() == "VO"
            if rec["audio"]:
                rec["speech"] = detect_speech(cfg, clip, exe)
            if abs(d - planned) > 1.5:
                issues.append("%s 实际 %.2fs 与计划 %ds 相差超过 1.5s" % (sid, d, planned))
            # VO（画外音/独白）是后期 TTS 贴上去的，片段里本来就没这条人声
            if rec["line"] and not rec["speech"] and not is_vo:
                issues.append("%s 有台词但未检测到人声" % sid)
            # ⚠ 「开口太晚」只在**这一镜确实有台词**时才检查。
            # 无台词的镜头里，VAD 会把风声、远处车声、鸟叫检成人声 ——
            # 拿它当台词时间去报「台词到 5.5s 才开口」是纯误报（实测踩过）。
            # 🔴 而且这条**只是提示**，不是缺陷：assemble 阶段本来就会按人声
            #    自动收紧（砍掉开口前的空等），所以报出来等于重复提醒、
            #    还让人以为成片有问题。降级成「提示」区，不进问题计数。
            if rec["line"] and rec["speech"] and d > 0 and rec["speech"][0][0] > 0.45 * d and not is_vo:
                notes.append("%s 台词到 %.1fs 才开口（占 %.0f%%），合成时已按人声自动收紧"
                             % (sid, rec["speech"][0][0], 100.0 * rec["speech"][0][0] / d))
            # 🔴 分辨率白名单：Agnes 视频模型实际会出 **720x1080**（不是 720x1280），
            #    竖屏 9:16 的合法宽高组合有多个，旧白名单只认 704x1280/720x1280，
            #    于是每一镜都报「与竖屏 720P 预期不符」——22 镜 22 条纯误报。
            #    现在按「竖屏 + 宽高比接近 9:16」来判断，不再拿固定像素串比对。
            if rec["res"]:
                try:
                    ww, hh = (int(x) for x in rec["res"].split("x"))
                    portrait = hh > ww
                    ratio_ok = hh > 0 and 0.5 <= (ww / float(hh)) <= 0.72
                    if not (portrait and ratio_ok):
                        issues.append("%s 分辨率 %s 不是竖屏 9:16" % (sid, rec["res"]))
                except Exception:
                    pass
        else:
            issues.append("%s 缺视频片段" % sid)
        rows.append(rec)

    # 角色资产
    chars = []
    for name in all_char_names(paths):
        cdir = char_dir(paths, name)
        if os.path.isdir(cdir):
            # 🔴 三视图可能在**共享角色库**里（本集目录没有但 cast/ 里有）。
            #    系列剧里角色都是复用的，只查本集目录会把所有复用角色
            #    都误报成「缺三视图」（实测 ep05 报了 maoge/maosao/daye 三个）。
            #    另外：只要有**角度图**（views/front.jpg 等）就说明角色资产是齐的——
            #    turnaround.jpg 是可选的设定稿，不是必需产物，不该当成缺陷。
            ta = os.path.join(cdir, "turnaround.jpg")
            views_ok = False
            for alt in _cast_char_dirs(paths):
                cand = os.path.join(alt, name, "turnaround.jpg")
                if os.path.exists(cand):
                    ta = cand
                    break
                vdir = os.path.join(alt, name, "views")
                if os.path.isdir(vdir) and any(f.lower().endswith(".jpg") for f in os.listdir(vdir)):
                    views_ok = True
            c = {
                "name": name,
                "source": os.path.exists(os.path.join(cdir, "source.jpg")),
                "face_ref": os.path.exists(os.path.join(cdir, "face_ref.jpg")),
                "turnaround": os.path.exists(ta) or views_ok,
            }
            if not c["turnaround"]:
                issues.append("角色 %s 缺三视图" % name)
            chars.append(c)

    props = []
    if os.path.isdir(paths["props"]):
        props = sorted(f[:-4] for f in os.listdir(paths["props"]) if f.endswith(".jpg"))

    clips_done = sum(1 for r in rows if r["clip"])
    plate_keys = {angle_key(x) for x in shots}
    scenes_done = sum(1 for k in plate_keys if os.path.exists(os.path.join(paths["scenes"], k + ".jpg")))
    frames_done = sum(1 for r in rows if r["frame"])
    speech_done = sum(1 for r in rows if r["speech"])
    dialogue = sum(1 for r in rows if r["line"])
    # 🔴 成片检查：只认 out/final.mp4 的话，用 --out 命名成别的（比如
    #    final-native.mp4 / final-tts.mp4）就全报「还没有成片」。
    #    现在扫 out/ 下所有成片（final*.mp4），报告里列出实际文件名。
    out_files = []
    if os.path.isdir(paths["out"]):
        out_files = sorted(f for f in os.listdir(paths["out"])
                           if f.lower().endswith(".mp4") and not f.startswith("_"))
    final = os.path.join(paths["out"], "final.mp4")
    final_ok = os.path.exists(final)
    if not final_ok and not out_files:
        issues.append("还没有成片 out/final.mp4")

    video_cost = total_actual * 0.025
    md = []
    md.append("# 成片审计报告 — %s" % cfg.get("title", ""))
    md.append("")
    md.append("- 项目目录：`%s`" % paths["root"])
    md.append("- 生成时间：%s" % time.strftime("%Y-%m-%d %H:%M:%S"))
    md.append("- 模型：%s（视频）/ %s（图片）/ %s（编剧）" % (
        cfg["agnes"].get("video_model"), cfg["agnes"].get("image_model"), cfg["agnes"].get("text_model")))
    md.append("- 镜头数：%d；计划总时长：%d 秒；实际片段总时长：%.2f 秒" % (
        len(rows), total_planned, total_actual))
    md.append("")
    md.append("## 一、流水线阶段")
    md.append("")
    md.append("| 阶段 | 命令 | 产物 | 状态 |")
    md.append("|---|---|---|---|")
    md.append("| 剧本与分镜 | `ac.py story` | `script/story.md`、`script/shots.json` | %s |" % (
        "OK" if os.path.exists(paths["story"]) else "缺失"))
    md.append("| 角色定妆 + 多视角 | `ac.py char-gen --tri` | `assets/characters/<name>/` | %d 个角色 |" % len(chars))
    md.append("| 道具图 | `ac.py prop-gen` | `assets/props/` | %d 张 |" % len(props))
    md.append("| 场景扩写 + 场景图 | `ac.py scene-gen` | `assets/scenes/` | %d/%d 个场景 |" % (scenes_done, len(plate_keys)))
    md.append("| 首帧图 | `ac.py frame` | `frames/` | %d/%d |" % (frames_done, len(rows)))
    md.append("| 视频 | `ac.py video` | `clips/` | %d/%d |" % (clips_done, len(rows)))
    md.append("| 合成 | `ac.py assemble` | `out/%s` | %s |"
              % (("、".join(out_files) if out_files else "final.mp4"),
                 "OK" if (final_ok or out_files) else "未完成"))
    md.append("")
    md.append("## 二、资产清单")
    md.append("")
    md.append("- 角色：" + "、".join(
        "%s（定妆%s / 三视图%s）" % (c["name"], "OK" if c["face_ref"] else "缺", "OK" if c["turnaround"] else "缺")
        for c in chars))
    md.append("- 道具：%d 张（%s）" % (len(props), "、".join(props) if props else "无"))
    md.append("- 场景板：%d/%d 个场景（同场景镜头共用一张板）；首帧：%d/%d；视频片段：%d/%d" % (
        scenes_done, len(plate_keys), frames_done, len(rows), clips_done, len(rows)))
    md.append("- 有台词镜头：%d 个；检测到人声：%d 个" % (dialogue, speech_done))
    md.append("")
    # 剧本自检：场景圣经 / 机位 / 人物白名单 / 服装锁
    story = load_json(paths["shots"])
    chars = {c.get("name"): c for c in (story.get("characters") or [])}
    script_issues = []
    for name, c in chars.items():
        if not (c.get("outfit_en") or "").strip():
            script_issues.append("角色 %s 没有 outfit_en（服装未锁定，会中途换衣服）" % name)
    seen_scene = {}
    for sh in shots:
        sc = sh.get("scene") or {}
        key = scene_key(sh)
        if sh.get("kind") == "recall":
            continue  # 回忆镜沿用前几集素材，自己的场景/机位描述没意义
        seen_scene.setdefault(key, sc)
        if len(sc.get("set") or []) < 4:
            script_issues.append("%s 的场景 %s 陈设不足（set 少于 4 条）" % (sh["id"], key))
        if not (sc.get("angles") or {}).get(sh.get("angle") or "wide"):
            script_issues.append("%s 的机位 %s 没有英文描述" % (sh["id"], sh.get("angle")))
        for n in (sh.get("cast") or []):
            if n not in chars:
                script_issues.append("%s 的 cast 里有未定义角色 %s" % (sh["id"], n))

    md.append("## 三、逐镜核对")
    md.append("")
    md.append("| 镜 | 景别 | 计划 | 实际 | 场景图 | 首帧 | 片段 | 分辨率 | 帧率 | 音轨 | 人声 | 台词 |")
    md.append("|---|---|---|---|---|---|---|---|---|---|---|---|")
    for r in rows:
        md.append("| %s | %s | %ds | %s | %s | %s | %s | %s | %s | %s | %s | %s |" % (
            r["id"], r["shot_size"] or "-", r["planned"],
            ("%.2fs" % r["actual"]) if r["actual"] else "-",
            "OK" if r["scene"] else "-", "OK" if r["frame"] else "-", "OK" if r["clip"] else "-",
            r["res"] or "-", r["fps"] or "-", "有" if r["audio"] else "无",
            ("%.2f-%.2fs" % r["speech"][0]) if r["speech"] else "-",
            (r["line"] or "-")))
    md.append("")
    md.append("## 三·五、剧本自检（场景圣经 / 机位 / 人物 / 服装）")
    md.append("")
    if script_issues:
        for x in script_issues:
            md.append("- ⚠ " + x)
            issues.append(x)
    else:
        md.append("- 全部通过：每个场景都有陈设清单与机位表，每个角色都有固定服装，每镜人物白名单有效。")
    md.append("")
    md.append("| 场景 | 陈设条数 | 机位 | 镜号 |")
    md.append("|---|---|---|---|")
    ang_map = {}
    for sh in shots:
        ang_map.setdefault(scene_key(sh), {}).setdefault(sh.get("angle") or "wide", []).append(sh["id"])
    for key, sc in seen_scene.items():
        for ang, ids in ang_map.get(key, {}).items():
            md.append("| %s | %d | %s | %s |" % (key, len(sc.get("set") or []), ang, "、".join(ids)))
    md.append("")

    md.append("## 四、质检结论")
    md.append("")
    if issues:
        md.append("发现 %d 个问题：" % len(issues))
        md.append("")
        for x in issues:
            md.append("- " + x)
    else:
        md.append("全部检查项通过：场景图、首帧、片段、分辨率、音轨、人声均正常。")
    if notes:
        md.append("")
        md.append("### 提示（不影响成片）")
        md.append("")
        for x in notes:
            md.append("- " + x)
    md.append("")
    md.append("## 五、成本估算")
    md.append("")
    md.append("- 视频：%.2f 秒 × $0.025/秒 = $%.3f（当前限时免费，实际 $0）" % (total_actual, video_cost))
    md.append("- 图片：约 %d 张（当前免费，实际 $0）" % image_count)
    md.append("")
    md.append("## 六、文件位置")
    md.append("")
    md.append("- 剧本：`script/story.md`")
    md.append("- 镜头表：`script/shots.json`")
    md.append("- 角色：`assets/characters/`")
    md.append("- 场景图：`assets/scenes/`")
    md.append("- 首帧：`frames/`")
    md.append("- 片段：`clips/`")
    md.append("- 成片：`out/final.mp4`")
    md.append("")

    md_path = os.path.join(paths["root"], "AUDIT.md")
    with open(md_path, "w", encoding="utf-8") as f:
        f.write("\n".join(md) + "\n")
    save_json(os.path.join(paths["root"], "audit.json"), {
        "generated": time.strftime("%Y-%m-%d %H:%M:%S"),
        "title": cfg.get("title"),
        "shots": rows, "characters": chars, "props": props,
        "total_planned": total_planned, "total_actual": round(total_actual, 2),
        "issues": issues,
    })
    info("审计报告 -> AUDIT.md（问题 %d 个）" % len(issues))
    return md_path


def cmd_audit(args):
    cfg, paths = load_project(args.dir)
    do_audit(cfg, paths)


# ----------------------------------------------------------------------------- check（剧本逻辑自检）

# 转折镜前必须出现的线索词——用来自动提示「转折缺铺垫」
TURN_HINTS = {
    "和解": ("犹豫", "松口", "心软", "道歉", "低头", "眼眶", "手", "看", "沉默", "收起", "放下"),
    "真相": ("不对劲", "细节", "奇怪", "异样", "偷偷", "藏", "假的", "其实是", "露出"),
    "身份": ("说辞", "借口", "遮", "挡", "躲", "谎", "假装", "掩"),
    "反败为胜": ("被压", "欺负", "抢", "夺", "落后", "缺", "资源", "但是", "却"),
}

# 结尾高潮的动作词——末镜只有台词没有这些词，说明是平淡结尾
ENDING_ACTION_WORDS = ("抱", "抓", "揪", "扇", "打", "扛", "抬", "扫", "泼", "浇",
                       "挥", "推", "拉", "扔", "冲", "跪", "鞠躬", "按", "揉", "搓",
                       "递", "塞", "接", "扶", "拍", "摸", "捏", "倒", "扑", "挤",
                       "冲上", "跑", "跳", "转身", "回头")


# ---------------------------------------------------------------- 问答闭环判定
# 标点集合：观众念台词感受的是实词多少，标点不占时间。
PUNCT = set(chr(c) for c in (0xff0c, 0x3002, 0xff01, 0xff1f, 0x3001, 0xff1b,
                           0xff1a, 0x2026, 0x2014, 0x300c, 0x300d, 0xff08,
                           0xff09, 0x2c, 0x2e, 0x21, 0x3f, 0x3b, 0x3a,
                           0x28, 0x29, 0x20, 0x22, 0x201c, 0x201d, 0x2018, 0x2019))


def _cn_bare(line):
    """去掉标点和空格，只留实词——观众念台词感受的是这个长度。"""
    return "".join(ch for ch in (line or "") if ch not in PUNCT)


def _is_real_question(line):
    """只认真问句：以问号结尾，或句尾带「吗/呢/?」这类疑问语气词。

    句中带「谁/怎么」但其实是陈述的（"我怎么知道"）不算，避免误报。
    """
    l = (line or "").strip()
    if not l:
        return False
    if l.endswith(("？", "?")):
        return True
    # 去掉省略号和语气词后的结尾判定
    tail = l.rstrip("…").rstrip()
    if tail.endswith(("吗", "呢")):
        return True
    # 结尾两字里出现疑问词（覆盖没标问号的写法）
    return any(w in tail[-3:] for w in ("谁", "哪儿", "哪里", "为何", "多少"))


def _is_answer_to(answer, question):
    """判断 answer 是不是对 question 的回答（粗判：共享实词或属于应答套语）。

    用于区分「同一个人下一镜在回答上一镜的问句」（合法）
    与「同一个人下一镜在讲别的事」（问句悬空）。
    """
    a = (answer or "").strip()
    if not a:
        return False
    # 常见的应答开头 / 短应答
    # 「就配」「没错」「配得上」这类是把对方的命题接过来否定，属于标准应答
    ACK = ("我", "就", "嗯", "是", "对", "好", "行", "在", "嗯嗯", "哈哈",
           "没", "不", "您", "您呐", "您也", "没错", "当然", "未必", "就是",
           "配", "能", "敢", "凭")
    if a[:1] in ACK or a.startswith(("这样", "怎么", "咋")):
        return True
    # 共享 2 字词组即视为相关
    STOP = ("您", "我", "他", "她", "这", "那", "什么", "怎么", "一个", "没有",
            "不是", "就在", "已经", "正在", "一下", "一个")
    aw = a
    for st in STOP:
        aw = aw.replace(st, " ")
    qw = question
    for st in STOP:
        qw = qw.replace(st, " ")
    kw = set()
    for seg in aw.split():
        for k in range(len(seg) - 1):
            kw.add(seg[k:k + 2])
    if not kw:
        return False
    return any(g in qw for g in kw)


def _is_soft_new_topic(line):
    """换人回答时，判断这句是否明显在讲别的事（用于给「观众能不能听出谁在答」提个醒）。"""
    l = (line or "").strip()
    if not l:
        return True
    # 以应答语开头，或很短（<=6 字）→ 大概率是在应答
    if l[:1] in ("嗯", "是", "对", "好", "行", "在", "我", "就", "没", "不"):
        return False
    return len(l) > 10


def _shot_text(s):
    """这一镜的全部可读文本。

    🔴 必须包含 frame.prompt（实测漏过）：
    「界碑」这类**画面线索**是写在 frame.prompt 里的
    （因为要真的画出来），只读 action/video_prompt 会漏掉，
    导致「反派天降」检查失效。
    """
    fr = (s.get("frame") or {}).get("prompt") or ""
    return " ".join([(s.get("action") or ""), (s.get("micro") or ""),
                      (s.get("video_prompt") or ""), (s.get("line") or ""), fr])


# =============================================================================
# 镜头体检（v2.0.0）—— ep11 实测：31 镜只有 1 种景别、0 个特写、30/31 镜没运动
#
# 🔴 为什么要机器查（ep11 观众原话）：
#   「对话的时候要有特写镜头来展现表情细节」← 特写 0 镜
#   「场景还是变化太多，角度一会儿又变了一会儿又变了」← 机位只有一种，但缺焦段/高度锚点
#   「镜头语言还是过于死板」← 30/31 镜静态，景别单一
#   这三条逐镜看每一条都合理，连起来才出事。人眼扫 31 镜很难不漏。
#
# 判定口径（与 references/shot_coverage.md 一致）：
#   景别取 shot_size，缺失时从 camera 句里认；都没有就判 "unknown"（算问题）。
#   「特写」= medium close-up / close-up / extreme close-up / insert / macro
# =============================================================================

# 景别 → 归一化标签。顺序有意义：先匹配更具体的。
# 🔴 two-shot（双人）必须和单人 medium 分开算——它们视觉差别不小，
#    合成一个标签会把「28 镜双人对话」误判成「28 镜同景别」。
_SHOT_SIZE_ORDER = ("insert", "macro", "extreme close-up", "close-up",
                    "medium close-up", "medium wide", "medium", "wide")


def _norm_shot_size(shot):
    """取这一镜的景别标签。

    🔴 实战里景别**不是**写在结构化字段上的（ep11/ep12/ep13 三集 100 镜，
    `shot_size` 全空、`camera` 全空），而是直接写进 `frame.prompt` 的
    framing 句和 `video_prompt` 的时间码里。所以识别要按这个优先级：
      ① shot_size  ② camera  ③ frame.prompt + video_prompt
    只查字段会把 100 镜全判成"没景别"，那是误报。
    """
    raw = (shot.get("shot_size") or "").strip().lower()
    if not raw:
        raw = (shot.get("camera") or "").strip().lower()
    if not raw:
        fr = (shot.get("frame") or {}).get("prompt") or ""
        raw = ("%s %s" % (fr, shot.get("video_prompt") or "")).lower()
    if not raw:
        return ""
    # 🔴 two-shot 单独成类：双人同框和单人 medium 视觉差别不小，
    #    混成一个标签会把「28 镜双人对话」误判成「28 镜同景别跳切」。
    if "two-shot" in raw or "two shot" in raw:
        # two-shot 前面若带景别（medium two-shot / wide two-shot），
        # 优先取那个更具体的景别，但保留"双人"这个信息。
        for k in _SHOT_SIZE_ORDER:
            if k in raw:
                return "two-shot " + k
        return "two-shot"
    for k in _SHOT_SIZE_ORDER:
        if k in raw:
            return k
    if "medium" in raw:
        return "medium"
    return raw


def _is_close_shot(size):
    """特写。带 "two-shot " 前缀的也要算（人数不影响它是不是特写）。"""
    z = (size or "").replace("two-shot ", "").strip()
    return z in ("medium close-up", "close-up", "extreme close-up", "insert", "macro")


def _is_wide_shot(size):
    z = (size or "").replace("two-shot ", "").strip()
    return z in ("wide", "medium wide")


def _check_camera_coverage(shots, issues, warns, paths=None):
    """镜头覆盖体检：景别单一 / 特写占比 / 相邻同景别 / wide 次数 / 越轴 / 字段缺失。

    对应 references/shot_coverage.md 第八节。
    """
    if not shots:
        return

    sizes = [_norm_shot_size(s) for s in shots]
    have = [z for z in sizes if z]

    # ---- ① 景别识别不到 = 这一镜没写景别 ----
    # 🔴 景别可以从 frame.prompt / video_prompt 里认（实战都这么写），
    #    所以只有三处都没有才判"没写"。
    missing_size = [s.get("id") for s, z in zip(shots, sizes) if not z]
    if missing_size:
        issues.append(
            "这些镜认不出景别（shot_size 空、camera 空、frame.prompt 里也没有）——%s。"
            "不写景别模型一律给中景，一集下来就是「死板」。"
            "写 shot_size 字段，或在 frame.prompt 里写明景别"
            "（见 references/shot_coverage.md）"
            % ("、".join(str(x) for x in missing_size[:8])
               + ("等 %d 镜" % len(missing_size) if len(missing_size) > 8 else "")))

    # ---- ①b 机位句的物理锚点 ----
    # 🔴 实战都把景别写进 frame.prompt，但**焦段/机位高度/物理锚点**往往没写。
    #    ep11 实测：「角度一会儿又变了一会儿又变了」——因为只有景别没有锚点，
    #    模型每生成一次就自己挑一个角度。
    #    判据：这一镜的文本里有没有镜头焦段（xxmm）或物理机位/运动词。
    ANCHOR_RE = re.compile(
        r"\b\d{2,3}\s?mm\b"          # 85mm / 35 mm
        r"|\bcamera\s+(?:at|on|resting|across|behind|over|from|beside)\b"
        r"|\beye[\s-]?level\b"
        r"|\blow\s+angle\b|\bhigh\s+angle\b|\boverhead\b"
        r"|\bstatic\b|\bpush[\s-]?in\b|\bpull[\s-]?out\b|\btilt\b|\btrack\b|\barc\b",
        re.I)
    no_anchor = []
    for s in shots:
        txt = " ".join([(s.get("camera") or ""),
                        ((s.get("frame") or {}).get("prompt") or ""),
                        (s.get("video_prompt") or "")])
        if not ANCHOR_RE.search(txt):
            no_anchor.append(s.get("id"))
    if no_anchor:
        warns.append(
            "这些镜的提示词里没有焦段/机位锚点/运动词（%s）——只写景别的话，"
            "模型每次生成会自己挑角度，同一场戏看着像换了好几个机位"
            "（ep11 观众原话：「角度一会儿又变了一会儿又变了」）。"
            "补一句 `on an 85mm lens, camera resting on the counter at eye level, static locked-off tripod`"
            % ("、".join(str(x) for x in no_anchor[:8])
               + ("等 %d 镜" % len(no_anchor) if len(no_anchor) > 8 else "")))

    # ---- ② 景别种类：全集只有一种 = 死板 ----
    # ep11 实测：31 镜只有 medium 一种 → 观众直接说「镜头语言过于死板」
    if len(shots) >= 6:
        # 🔴 景别"种类"要把 two-shot 去掉前缀再算大类：
        #    medium two-shot 和 medium 单人属于同一档景别，区别在人数不在景别。
        distinct = sorted(set(z.replace("two-shot ", "").strip() for z in have))
        if len(distinct) <= 1 and have:
            issues.append(
                "全片 %d 镜只有一种景别（%s）——观众会直接说「镜头语言死板」。"
                "对话戏至少要 wide（定空间）+ medium close-up（表情）+ insert（手/道具）三种。"
                "见 references/shot_coverage.md" % (len(shots), distinct[0]))

    # ---- ③ 特写占比：对话戏至少 30% ----
    # ep11 实测：特写 0/31 镜 → 观众要「用特写展现表情细节」
    if len(shots) >= 8:
        n_close = sum(1 for z in sizes if _is_close_shot(z))
        pct = int(100.0 * n_close / len(shots))
        if pct < 30:
            issues.append(
                "特写（medium close-up / close-up / insert）只有 %d 镜，占 %d%%，低于 30%% —— "
                "对话戏的表情全靠特写，缺了就是「只有两张脸在中间说话」。"
                "把有台词的关键镜改成 medium close-up（脸占画面三分之一）"
                % (n_close, pct))

    # ---- ④ 相邻镜景别：连续 3 镜**同景别且同机位** = 跳切 ----
    # 🔴 必须加机位条件：同景别但机位不同（比如从 table 切到 two-shot），
    #    画面角度变了，观众读到的是"换了个角度"，不是跳切。
    #    ep07 S37-S42 就是这种——景别全是 medium，但机位在 two-shot/table 之间换。
    best_run = []          # [(idx, size, angle), ...]
    cur = []
    for i, z in enumerate(sizes):
        ang = (shots[i].get("angle") or "wide").strip()
        if z and cur and cur[-1][1] == z and cur[-1][2] == ang:
            cur.append((i, z, ang))
        elif z:
            cur = [(i, z, ang)]
        else:
            cur = []
        if len(cur) > len(best_run):
            best_run = list(cur)
    if len(best_run) >= 3:
        issues.append(
            "连续 %d 镜同一景别**且同一机位**（%s / %s）——剪在一起观众读到的是跳切，"
            "不是换镜头。相邻镜必须换一档景别，或换机位"
            "（wide → medium close-up → medium → insert）。涉及：%s"
            % (len(best_run), best_run[0][1], best_run[0][2],
               "→".join(str(shots[i].get("id")) for i, _, _ in best_run)))

    # ---- ⑤ wide 至少 2 次（开场 + 结尾）----
    if len(shots) >= 8:
        n_wide = sum(1 for z in sizes if _is_wide_shot(z))
        if n_wide < 2:
            warns.append(
                "wide / medium wide 只有 %d 镜——开场和结尾各需要一个交代空间的镜头，"
                "少一个整集就像一直贴在脸上说话" % n_wide)

    # ---- ⑥ 越轴：同一场景内同一角色的左右位置不能变 ----
    # 🔴 ep11 实测：S31 猫哥突然从右跳到左。
    #    判据：同一个 angle（= 同一个机位）下，同一角色的机位句里
    #    左/右的位置词不能翻转。camera 句里没有位置词就查不出来，跳过。
    POS_WORDS = (("left", "left"), ("right", "right"),
                 ("画面左", "left"), ("画面右", "right"),
                 ("画左", "left"), ("画右", "right"),
                 ("on the left", "left"), ("on the right", "right"),
                 ("screen left", "left"), ("screen right", "right"))
    side_by_angle = {}
    for s in shots:
        ang = (s.get("angle") or "wide").strip()
        cam = (s.get("camera") or "").strip().lower()
        if not cam:
            continue
        hits = set()
        for w, tag in POS_WORDS:
            if w in cam:
                hits.add(tag)
        if len(hits) != 1:
            continue  # 没有位置词，或同时写了左右（本身就有问题，另说）
        side_by_angle.setdefault((ang, s.get("char")), set()).update(hits)
    for (ang, who), sides in side_by_angle.items():
        if len(sides) > 1:
            issues.append(
                "机位「%s」下角色「%s」的位置左右翻转了（%s）——这是越轴，"
                "观众会突然不知道谁站在哪。同一机位的左右写死不变"
                % (ang, who or "?", "/".join(sorted(sides))))

    # ---- ⑦ 场景板必须在（angle 有对应板）----
    # 🔴 ep07 事故：机位定义 7 个、场景板只有 4 个，缺板的镜
    #    没喂场景参照，模型自由发挥 → 场景直接漂到另一家店。
    #    这条能查：assets/scenes/{场景}__{机位}.jpg 不存在就是没板。
    if paths:
        sp = paths.get("scenes")
        if sp and os.path.isdir(sp):
            miss = []
            for s in shots:
                ang = (s.get("angle") or "wide").strip() or "wide"
                sc = s.get("scene") or {}
                sid = (sc.get("id") or "").strip()
                if not sid:
                    continue
                p = os.path.join(sp, "%s__%s.jpg" % (
                    re.sub(r"[^\w\-]+", "_", sid),
                    re.sub(r"[^\w\-]+", "_", ang)))
                if not os.path.exists(p):
                    miss.append("%s(%s)" % (s.get("id"), ang))
            if miss:
                issues.append(
                    "这些镜的机位没有对应场景板——%s。"
                    "没板 = 没喂场景参照，模型会自己编一个场景（实测直接漂到另一家店，甚至画成日式）。"
                    "先跑 ac.py scene-gen 补齐，或把 angle 改指到已有板的机位上"
                    % ("、".join(miss[:8]) + ("等 %d 镜" % len(miss) if len(miss) > 8 else "")))


def _check_structural_holes(shots, issues, warns, paths=None):
    """🔴 结构级逻辑硬伤检查（ep05 实测，用户反馈「情节不顺畅」）。

    之前 do_logic_check 只查**字段完整性**（because 有没有填、intensity 分布），
    所以 ep05 全绿，但连起来看有三处硬伤：
      ① **反派天降** —— 挖了 14 秒的菜，讹人的老乡才慢悠悠出现。
         观众第一个问题是「他刚才在哪、怎么现在才发现」。
      ② **问句和答句不是同一个问题** —— 问「一斤卖几个钱」，答「您尝尝值不值这个价」。
         问的是价格，答的是好吃程度，老汉全程没答那句问。
      ③ **突然离场又回来** —— 化解完了「端起锅就跑」，下一镜又坐回去吃饭。

    这三条都会「逐镜看没问题、连起来看莫名其妙」，靠人眼看 22 镜很难不漏，
    所以必须机器查。
    """

    # ---------- ① 反派天降：冲突方首次出现前，有没有交代过他的存在 ----------
    # 判定：某个角色（尤其冲突方）首次出现在 N 镜，
    #       检查他出现之前的 N-1 镜里有没有任何一句提到他（名字/身份/来由）。
    # 「来由线索」专用词表：只认**归属/标记**类，
    # 不能把「快步走」「赔钱」「谁让你们」算进来——
    # 那是冲突**本身**的描述，不是「他为什么在这儿」的交代。
    ORIGIN_HINTS = ("界碑", "石碑", "石牌", "石柱", "界石", "围栏", "栅栏",
                     "标记", "木牌", "牌子", "从我家的", "守着的", "我家的地",
                     "我家那片", "我家这坡", "是他们的", "是我家的", "这地是",
                     "这块地是", "我们家", "我家地", "祖上的", "祖传的地")
    CONFLICT_HINTS = ("讹", "找上门", "拦住去路", "拦下", "拦住了",
                      "赔钱", "要钱", "算账", "讨个说法", "凭什么", "谁让你们",
                      "这地", "这块地", "这片地", "我家的", "是我家的")
    # ⚠️ 之前这里写了 "的地" 和 "走过来" —— **"的地" 几乎每句中文都有**，
    #    导致 has_hint 永远为真，反派天降的检查形同虚设（实测反例漏报）。
    #    现在只保留有区分度的词。
    for i, s in enumerate(shots):
        cast = [c for c in (s.get("cast") or []) if c]
        if not cast:
            continue
        txt = _shot_text(s)
        # 冲突感强的一镜（intensity <= -3 或 purpose=转折 且台词带火药味）
        hot = (s.get("intensity") or 0) <= -3 or any(
            k in txt for k in ("赔钱", "谁让你们", "不许", "滚", "赔"))
        if not hot:
            continue
        newcomers = [c for c in cast if i > 0 and c not in (shots[i - 1].get("cast") or [])]
        if not newcomers:
            continue
        # 🔴 只对**真正的对抗方**判定（实测 ep03 误报）：
        #    ep03 S09 猫嫂（主角）被当成冲突方、S10 新闻主播（媒体）被当成冲突方——
        #    都不是「找茬的人」。
        #    判定：这一镜必须真的有**对抗性台词**（索赔/质问/威胁/驱赶），
        #    而且说话人就是那个新人，才算冲突方。
        line = (s.get("line") or "").strip()
        spk = (s.get("speaker") or "").strip()
        hostile = any(k in line for k in ("赔钱", "要钱", "谁让你们", "凭什么",
                                          "不许", "滚", "滚开", "算账", "欠",
                                          "报警", "赔我", "给钱", "拿走"))
        if not hostile:
            continue
        if spk and spk not in newcomers:
            # 说话人不是新人 → 这一镜的对抗不是新人发起的，跳过
            continue
        # 往前看 3 镜（最多）有没有交代
        lookback = " ".join(_shot_text(x) for x in shots[max(0, i - 3):i])
        has_hint = any(k in lookback for k in ORIGIN_HINTS)
        # 🔴 同一镜里交代来由也算数（实测 ep05 修法）：
        #    「老汉**从坡边那块旧石碑的方向**快步走来」——
        #    观众在画面里看到了界碑、看到他从界碑那边来，
        #    「他刚才在哪」的疑问当场消解，不必非要在前一镜埋。
        self_hint = any(k in txt for k in ORIGIN_HINTS)
        if not (has_hint or self_hint):
            # 冲突方是「陌生角色」（前面没出现过）且没任何铺垫 → 天降
            for nc in newcomers:
                appeared_before = any(nc in (x.get("cast") or []) for x in shots[:i])
                if appeared_before:
                    continue
                issues.append(
                    "%s 冲突方「%s」是**天降**的 —— 前面 3 镜完全没交代过他的存在，"
                    "观众会问「他刚才在哪、怎么现在才发现」。"
                    "修法：提前一镜埋信息（界碑/围栏/标牌/村民提过这块地有人管/"
                    "或主角先说了「这是谁家的」但没人当回事），冲突才有根"
                    % (s.get("id"), nc))

    # ---------- ② 问句与答句是不是同一个问题 ----------
    # 关键：不能只看「下一镜有没有台词」，要看**答的是不是同一个问题**。
    # 问价格 → 答好不好吃 = 没答。
    Q_TOPIC = {
        "价": ("价", "多少钱", "几个钱", "卖", "斤", "贵", "便宜", "值", "算"),
        "值": ("值", "划算", "值不值", "配", "亏", "赚"),
        "好吃": ("好吃", "香", "难吃", "味道", "尝", "好吃吗"),
        "哪": ("哪", "哪儿", "哪里", "在哪"),
        "谁": ("谁",),
        "怎么": ("怎么", "咋"),
        "为什么": ("为什么", "为啥", "原因"),
        "是不是": ("是不是", "对不对", "行不行", "好不好"),
    }

    def q_topic(line):
        l = line or ""
        # 先判更具体的
        if any(k in l for k in ("几个钱", "多少钱", "卖几个", "一斤")):
            return "价"
        if "值不值" in l or "值" in l and "不值" not in l:
            return "值"
        for k, words in Q_TOPIC.items():
            if k in ("价", "值"):
                continue
            if any(w in l for w in words):
                return k
        return None

    for i, s in enumerate(shots[:-1]):
        line = (s.get("line") or "").strip()
        if not _is_real_question(line):
            continue
        topic = q_topic(line)
        if not topic:
            continue
        nxt = shots[i + 1]
        nline = (nxt.get("line") or "").strip()
        ntopic = q_topic(nline)
        # 答句必须在同一话题上（或者完全没话题词 = 泛化应答）
        if not nline:
            continue
        if ntopic and ntopic != topic:
            issues.append(
                "%s 问的是「%s」（%s），但下一镜 %s 回答的是「%s」（%s）—— "
                "**问的和答的不是一回事**，被问的人全程没答那句问，观众会一直等着听答案"
                % (s.get("id"), line, topic, nxt.get("id"), nline, ntopic))
        elif not ntopic and not any(k in nline for k in ("您", "咱", "我")):
            warns.append(
                "%s 问句「%s」的下一镜 %s 台词「%s」看不出是否在应答 —— 确认一下"
                % (s.get("id"), line, nxt.get("id"), nline))

    # ---------- ③ 突然离场又回来 ----------
    # 判定：某镜里出现「跑/走/撤/溜」等离场动作，下一镜或下两镜里同一批人又回来了
    #       且中间没有任何交代他们为什么回来 → 观众懵。
    LEAVE = ("就跑", "跑走", "撒腿跑", "钻进了草丛", "溜了", "逃走", "跑掉",
             "一窝蜂", "端起锅就跑", "跑了", "离开", "散去")
    BACK = ("坐下", "坐下来", "摆开", "宴", "回来", "回到", "又坐", "围过来",
            "盛饭", "夹了一筷子", "给每个人")
    for i, s in enumerate(shots[:-1]):
        txt = _shot_text(s)
        if not any(k in txt for k in LEAVE):
            continue
        # 往后 2 镜
        window = shots[i + 1:i + 3]
        if not window:
            continue
        back_txt = " ".join(_shot_text(x) for x in window)
        if any(k in back_txt for k in BACK):
            # 中间有没有交代「为什么回来」
            bridge = " ".join(_shot_text(x) for x in window)
            explains = any(k in bridge for k in (
                "又回来了", "回来了", "折返", "掉头", "回头", "算了", "舍不得",
                "索性", "干脆", "算了留下", "还是留下", "又坐下",
                # 🔴 补（ep05 S20/S21 修法）：把跑掉的人**请回来 / 追回来**，
                #    也是交代折返，常见的说法还有「拉回来」「拽回来」「请回」。
                "追上来", "追回去", "追了", "请回来", "请回", "拉回来", "拉回",
                "拽回来", "拽回", "劝回来", "劝回", "硬拉", "拉回座位",
                "重新摆开", "重新开席", "又开席", "重新坐"))
            if not explains:
                issues.append(
                    "%s 出现「跑/走」的离场动作，但 %s 又聚回来吃饭 —— "
                    "中间没有任何交代为什么折返，观众会懵「跑了怎么又回来了」。"
                    "修法：① 删掉离场镜；② 或者补一句交代（羊大爷「跑啥，菜都炒好了」）"
                    % (s.get("id"), "/".join(x.get("id") for x in window)))

    # ---------- ④ 冲突镜之前有没有「利益/前提」的铺垫 ----------
    # 反派要讹人，前提是他**有理**（哪怕是歪理）。如果冲突方一上来就纯发火，
    # 而观众从没听过他索赔的依据，主角接战就没意义。
    for i, s in enumerate(shots):
        if (s.get("intensity") or 0) > -3:
            continue
        line = (s.get("line") or "").strip()
        if not line:
            continue
        if not any(k in line for k in ("赔", "钱", "我家", "我家的", "这是我的", "要钱")):
            continue
        # 索赔依据要在冲突前 3 镜里有影子（提到地/归属/这是谁家的）
        lookback = " ".join(_shot_text(x) for x in shots[max(0, i - 3):i])
        if not any(k in lookback for k in ("界", "碑", "牌", "围栏", "栅栏", "谁家的",
                                          "这片", "这坡", "地", "标记", "标识", "绳子")):
            warns.append(
                "%s 反派索赔（%s）但前 3 镜没有任何「这片地是谁的」的铺垫 —— "
                "建议提前埋一个界碑/围栏/标牌，观众才会觉得「哦原来是他们的地」"
                "而不是「这老头怎么知道这是他家的」" % (s.get("id"), line))

    # ---------- ④ 首尾帧接力配置校验（chain 命令配套，2026-10-25 加）----------
    # link=prev：本镜首帧取上一镜视频尾帧。链上每一环的上一镜必须存在且不是
    # 回忆/复用片段（那种不是本集新生成的视频，没有可接的尾帧）。
    # 🔴 有人物的镜不许连传超过 2 段（ep04 脸漂移事故：尾帧接力一镜一镜往下传，
    #    脸会累积漂移）。无脸特写镜（no_faces）没有脸可漂，连传正是它的用途。
    LINK_WORDS = ("prev", "tail", "prev-tail", "prev_tail", LINK_REF_WORD)
    link_run = 0
    for i, s in enumerate(shots):
        sid = s.get("id")
        link = (s.get("link") or "").strip().lower()
        if link in LINK_WORDS:
            if i == 0:
                issues.append("%s 配了 link=%s，但它是第一镜，没有上一镜可接" % (sid, link))
                link_run = 0
                continue
            prev = shots[i - 1]
            if prev.get("reuse") or prev.get("recall"):
                issues.append("%s 接 %s 的尾帧，但 %s 是回忆/复用片段，没有新视频尾帧可接"
                              % (sid, prev.get("id"), prev.get("id")))
            if not s.get("no_faces"):
                link_run += 1
                if link_run >= 3:
                    issues.append(
                        "%s 是有人物的镜，却连在第 %d 段尾帧接力链上 —— "
                        "有人物的镜最多连传 2 段（ep04 脸漂移事故：脸会一镜一镜累积漂移）。"
                        "改法：第 3 段起改成 tail_frame=next（两端锚首帧，漂不走），"
                        "或者这段本来就是无脸特写的话加 no_faces=True"
                        % (sid, link_run))
            else:
                link_run = 0
        else:
            link_run = 0
        tf = s.get("tail_frame")
        if tf:
            key = str(tf).strip().lower()
            if key == "next":
                if i + 1 >= len(shots):
                    issues.append("%s 配了 tail_frame=next，但它是最后一镜，没有下一镜首帧" % sid)
            elif key not in ("", "false", "none") and paths:
                tgt = os.path.join(paths["frames"], str(tf).strip() + ".jpg")
                if not os.path.exists(tgt):
                    warns.append("%s 尾帧指向 %s.jpg，但该首帧还没生成（先跑 frame）" % (sid, tf))


def do_logic_check(cfg, paths):
    """剧本阶段逻辑自检：因果链 / 情绪曲线 / 转折铺垫 / 结尾高潮。

    对应 references/logic_check.md。输出问题清单，有问题时退出码非 0。
    """
    story = load_json(paths["shots"], {"shots": []})
    shots = story.get("shots") or []
    if not shots:
        die("script/shots.json 里没有镜头")
    issues = []
    warns = []

    # ---- 0. 角色档案（characters 字段）----
    # 🔴 shots.json 顶层缺 characters 时，_cast_clause 拿不到任何角色描述，
    #    白名单里只剩角色名（"1) maoge (maoge)"），双人同框的镜头模型会把两张脸
    #    "平均"——猫哥的海豹重点色面罩被冲淡（ep04 S05/S06 真实事故）。
    chars_meta = story.get("characters") or []
    if not chars_meta:
        warns.append(
            "shots.json 顶层没有 characters 字段 —— 首帧的服装锁和锁脸描述都拿不到，"
            "双人同框时模型会把两张脸「平均」。加 characters: [{name, desc_en, outfit_en}]")
    else:
        allcast = set()
        for s in shots:
            for c in (s.get("cast") or []):
                allcast.add(c)
        no_meta = [c for c in sorted(allcast)
                   if c not in {str((x or {}).get("name")) for x in chars_meta}]
        if no_meta:
            warns.append(
                "这些角色在 characters 里没有档案（首帧锁不住脸和服装）：%s" % "、".join(no_meta))

    # ---- 1. 因果链字段 ----
    for s in shots:
        sid = s.get("id") or "?"
        if not (s.get("because") or "").strip():
            issues.append("%s 没有 because（为什么会有这一镜）" % sid)
        if not (s.get("audience") or "").strip():
            warns.append("%s 没有 audience（观众此刻该想什么）" % sid)

    # ---- 2. 情绪曲线 ----
    ints = []
    for s in shots:
        v = s.get("intensity")
        if isinstance(v, (int, float)):
            ints.append((s.get("id"), float(v)))
        else:
            ints.append((s.get("id"), None))
    vals = [v for _, v in ints if v is not None]
    if len(vals) == len(ints) and vals:
        if max(vals) - min(vals) < 2:
            issues.append("情绪曲线太平（最高 %.0f 最低 %.0f，至少要差 2）" % (max(vals), min(vals)))
        for i in range(2, len(vals)):
            if vals[i] == vals[i - 1] == vals[i - 2]:
                issues.append("%s %s %s 连续三镜 intensity 都是 %.0f"
                              % (ints[i - 2][0], ints[i - 1][0], ints[i][0], vals[i]))
    else:
        warns.append("部分镜头没有 intensity（情绪曲线无法检查）")

    # ---- 2·五 短剧节奏门禁：首钩 / 爆点数 / 尾钩 / 关系网闭环 ----
    # 🔴 参考 short-drama-writer 的短剧节奏铁律（这四条我原来完全没有）：
    #   ① **首钩**：第一镜 3 秒内必须有钩子（冲突前置/强悬念/极致反差），
    #      不许从「人物起床、走路」这种铺垫开场。
    #   ② **爆点数 ≥3**：一集里至少要有 3 个刺激点（冲突/反转/爽点/揭穿），
    #      不然就是一条平铺直叙的流水账。
    #   ③ **尾钩**：最后一镜必须留钩子（悬念/危机/反转），不能自然收尾。
    #   ④ **关系网闭环**：≥3 角色时，每个角色至少和另一个角色同框过一次——
    #      孤立角色就是凑人数的，模型还会画丢。
    if shots:
        # ① 首钩
        first = shots[0]
        ftxt = _shot_text(first)
        HOOK_WORDS = ("冲突", "对峙", "质问", "赔钱", "吵架", "打架", "抢", "打",
                      "突然", "竟然", "居然", "不料", "反倒", "愣住", "震惊",
                      "瞪", "怒", "吼", "拦住", "追", "闯", "摔", "掀",
                      "凭什么", "谁让", "你敢", "别动", "住手", "反转", "揭穿")
        first_line = (first.get("line") or "").strip()
        has_hook = any(k in ftxt for k in HOOK_WORDS)
        if not has_hook and not first_line:
            warns.append(
                "%s 是第一镜，但没有冲突/悬念/反差的钩子 —— "
                "短剧铁律：前 3 秒就要抓住人，不许从铺垫开场"
                % first.get("id"))

        # ② 爆点数
        #    ⚠️ 词表要够宽，且**必须扫台词**——
        #    爆点常常就在台词里（「就配」「您尝尝」「赔钱！」），
        #    只扫动作描述会漏成 0 处（实测三集都误报「0 处」）。
        BEAT_WORDS = ("打脸", "反转", "亮出", "揭露", "翻盘", "逆转", "耳光", "巴掌",
                      "撕", "摔", "跪下", "揭穿", "愣住", "震惊", "瞪", "傻眼",
                      "不服", "认输", "服了", "折服", "征服", "抢", "护",
                      "接单", "接了", "赔钱", "凭什么", "谁让", "值不值",
                      "我家的", "我的味道", "尝尝", "就配", "够吃一辈子",
                      "没人要", "别挖", "住手", "你敢", "滚")
        alltxt = " ".join(_shot_text(x) for x in shots)
        beats = sum(alltxt.count(w) for w in BEAT_WORDS)
        # 情绪落差也算爆点：强度跳变 ≥3 的地方
        jumps = 0
        for i in range(1, len(shots)):
            a = shots[i - 1].get("intensity") or 0
            b = shots[i].get("intensity") or 0
            if abs(a - b) >= 3:
                jumps += 1
        beats_total = beats + jumps
        if beats_total < 3 and len(shots) >= 8:
            warns.append(
                "全片刺激点约 %d 处（建议 ≥3）—— "
                "短剧要有「打脸/反转/揭穿」这类爆点，"
                "不然就是一条流水账。检查是不是冲突都压在最后一段"
                % beats_total)

        # ③ 尾钩
        last = shots[-1]
        ltxt = _shot_text(last)
        TAIL_WORDS = ("悬念", "回头", "追", "来了", "电话", "又", "还没完",
                      "却", "突然", "结果", "怎么", "为什么", "愣", "惊",
                      "看着", "望着", "消失", "不见", "远处", "身后")
        tail_line = (last.get("line") or "").strip()
        if not any(k in ltxt for k in TAIL_WORDS) and not tail_line.endswith(("！", "？")):
            warns.append(
                "%s 是最后一镜，但没有尾钩（悬念/危机/反转）—— "
                "要么在结尾留个钩子，要么用动作收（见 ending_modes.md）"
                % last.get("id"))

        # ④ 关系网闭环
        #    只算**同框过**就算有关系（群戏里的配角也算数），
        #    真正的问题是「从没出现过」而不是「没和别人同框」。
        appeared = set()
        co = {}
        for s in shots:
            cs = [c for c in (s.get("cast") or []) if c]
            appeared.update(cs)
            for a in cs:
                for b in cs:
                    if a != b:
                        co.setdefault(a, set()).add(b)
        never = [c.get("name") for c in chars_meta
                 if c.get("name") and c.get("name") not in appeared]
        if never:
            warns.append(
                "这些角色从头到尾没出现过：%s —— "
                "要么给他一场戏，要么从 characters 里删掉（写了不演的角色是浪费）"
                % "、".join(never))

    # ---- 3. 转折镜铺垫 ----
    # 判定方式：把 because 里提到的「上一镜的东西」拿去前两镜的文本里找。
    # 找不到 = 观众不可能预感到这个转折（因为依据根本没出现在画面里）。
    STOP = ("因为", "所以", "这一镜", "上一镜", "这一", "上一", "镜头", "观众", "此刻",
            "该想", "什么", "已经", "正在", "于是", "就在", "而是", "不是", "没有", "一个")
    for i, s in enumerate(shots):
        purpose = (s.get("purpose") or "").strip()
        if purpose not in ("转折", "高潮"):
            continue
        prev_txt = ""
        for j in range(max(0, i - 2), i):
            prev_txt += " ".join(str(shots[j].get(k) or "") for k in ("action", "micro", "line"))
        because = (s.get("because") or "").strip()
        if not prev_txt.strip():
            issues.append("%s 是「%s」镜，但前两镜没有任何内容可作铺垫" % (s.get("id"), purpose))
            continue
        if not because:
            continue
        # 从 because 里切出 2 字词组，去掉停用词
        kw = set()
        b = because
        for st in STOP:
            b = b.replace(st, " ")
        for seg in b.split():
            for k in range(len(seg) - 1):
                g = seg[k:k + 2]
                if g not in ("这一", "所以", "因为", "镜头", "观众"):
                    kw.add(g)
        if not kw:
            continue
        hit = [g for g in kw if g in prev_txt]
        if not hit:
            issues.append("%s 是「%s」镜，但它的依据在前两镜里找不到（观众不可能预感到）：%s"
                          % (s.get("id"), purpose, because))

    # ---- 4. 结尾高潮 ----
    last = shots[-1]
    lid = last.get("id")
    mode = (last.get("ending_mode") or "").strip()
    if not mode:
        issues.append("%s 是最后一镜，但没有 ending_mode（结尾必须是动作高潮，见 references/ending_modes.md）" % lid)
    li = last.get("intensity")
    if not isinstance(li, (int, float)):
        warns.append("%s 没有 intensity" % lid)
    else:
        known = [v for _, v in ints if isinstance(v, (int, float))]
        if known and li < max(known) - 1:
            issues.append("%s 末镜 intensity=%.0f，明显低于全片最高 %.0f（结尾应该是峰或接近峰）"
                          % (lid, li, max(known)))
    last_action = "%s %s" % (last.get("action") or "", last.get("video_prompt") or "")
    if not any(w in last_action for w in ENDING_ACTION_WORDS):
        issues.append("%s 末镜看不到任何肢体动作词，只有台词 → 这是平淡结尾" % lid)
    if (last.get("duration") or 0) < 5:
        warns.append("%s 末镜只有 %ss，动作可能演不完，建议 ≥ 6s" % (lid, last.get("duration")))
    if not (last.get("sfx") or []):
        warns.append("%s 末镜没有音效，结尾会显得干" % lid)

    # 🔴 触发条件要严：ep03 是温情剧，里面也切菜炒豆角，但**不是美食号**。
    # 判定：场景名必须命中 FOOD_SCENE，且≥3 镜在做菜动作；
    # 另外「自家灶间」这种生活场景要排除——那是顺手做饭，不是美食号主线。
    FOOD_SCENE = ("后厨", "厨房", "灶间", "kitchen", "后场", "中央厨房")
    NOT_FOOD_SCENE = ("自家", "家里", "家灶", "客厅", "院子")
    COOK_KW = ("炒", "颠勺", "颠锅", "翻锅", "下锅", "装盘", "妥菜", "备菜",
               "热锅", "切菜", "剁", "wok", "toss", "chop", "cleaver", "plating")
    cook_shots = [s for s in shots
                  if any(k in ((s.get("scene") or {}).get("id") or "") for k in FOOD_SCENE)
                  and not any(k in ((s.get("scene") or {}).get("id") or "")
                              for k in NOT_FOOD_SCENE)]
    #自家灶间不算；那就把「自家灶间」从 FOOD_SCENE 里去掉的效果等价
    food_mode = len(cook_shots) >= 3 and sum(
        1 for s in cook_shots
        if any(k in ((s.get("action") or "") + (s.get("video_prompt") or ""))
               for k in COOK_KW)) >= 3

    if food_mode:
        # 连续无台词的做菜镜 = 炒菜段（用户原话：炒菜的镜头一句台词都不要）
        best, cur = [], []
        for s in shots:
            txt = (s.get("action") or "") + " " + (s.get("video_prompt") or "")
            silent = not (s.get("line") or "").strip()
            cooking = silent and any(k in txt for k in COOK_KW)
            if cooking:
                cur.append(s)
                if sum(x.get("duration") or 0 for x in cur) > \
                        sum(x.get("duration") or 0 for x in best):
                    best = list(cur)
            else:
                cur = []
        cook_dur = sum(s.get("duration") or 0 for s in best)
        if cook_dur < 30:
            warns.append(
                "炒菜段只有 %.1f 秒（%d 镜），美食号至少要 30 秒纯做菜画面才够看"
                "（见 references/food_show.md）" % (cook_dur, len(best)))
        # 招牌动作：切菜 / 颠勺 / 装盘，至少命中 3 种
        KNIFE = ("切", "剁", "刀")
        TOSS = ("颠", "翻锅", "抛", "接住")
        PLATE = ("装盘", "摆盘", "妥菜", "瓷盘", "甩进", "白瓷盘", "盘里")
        hits = []
        alltxt = " ".join((s.get("action") or "") + (s.get("video_prompt") or "")
                          for s in shots)
        if any(k in alltxt for k in KNIFE):
            hits.append("切菜")
        if any(k in alltxt for k in TOSS):
            hits.append("颠勺/翻锅")
        if any(k in alltxt for k in PLATE):
            hits.append("装盘")
        if len(hits) < 3:
            warns.append("美食号招牌动作只找到 %s（%d 种），至少要有切菜/颠勺/装盘三种"
                         % ("、".join(hits) or "无", len(hits)))

        # ---- 6.2 温度梯度（用户明确要求：不要出现穿帮镜头）----
        # 观众对温度是敏感的：上一镜说「油冒烟」，下一镜说「油炸开」，物理上不成立。
        # 见 references/heat_ladder.md
        SMOKE = ("冒烟", "起烟", "油烟大", "smoking", "smoke")
        EXPLODE = ("炸开", "爆开", "explode", "erupt", "violent")
        LOWHEAT = ("小火", "最小火", "文火", "low flame", "lowest", "low blue")
        HIGHHEAT = ("大火", "猛火", "旺火", "high flame", "roaring")
        TEMP_UP = ("调大", "转大", "开大", "knob UP", "turns the burner knob UP")
        TEMP_DOWN = ("调小", "转小", "拧小", "调至小", "knob DOWN", "flame down")
        LID_MIN = ("盖上锅盖", "盖锅盖", "盖上盖", "压住锅盖", "cover the wok",
                   "lifts a round metal lid", "lowers a round metal lid")
        STEAM_BURST = ("蒸汽腾起", "白汽腾", "蒸汽爆发", "burst of white steam",
                       "dense burst", "一股白汽腾起来", "蒸汽冲")
        STEAM_THIN = ("薄薄一层", "持续渗出", "细线", "thin veil", "thin wisps")
        for s in best:                       # best = 炒菜段那几镜
            txt = (s.get("action") or "") + " " + (s.get("video_prompt") or "")
            sid = s.get("id")
            has_smoke = any(k in txt for k in SMOKE)
            has_explode = any(k in txt for k in EXPLODE)
            # ① 同一镜里既冒烟又炸开 = 物理矛盾（冒烟的油遇干料是焙不是炸）
            if has_smoke and has_explode:
                issues.append("%s 同镜里既有「冒烟」又有「炸开」—— 冒烟的油已经过热，"
                              "下干料是焙不是炸，会穿帮（见 references/heat_ladder.md）" % sid)
            # ② 说冒烟了，就不能再写「五成热/还没冒烟」
            #    🔴 「还没冒烟 / NOT yet smoking / 不冒烟」是**否定**表述，不能算「写了冒烟」——
            #    这里要把否定句剥掉再判，否则「还没冒烟」会被误判成「写了冒烟」。
            neg_smoke = re.sub(r"(还没冒烟|没有冒烟|不冒烟|not yet smoking|NOT yet smoking|"
                               r"is not smoking|不冒青烟)", "", txt, flags=re.I)
            real_smoke = any(k in neg_smoke for k in SMOKE)
            if real_smoke and ("五成" in txt or "not yet smoking" in txt
                               or "NOT yet smoking" in txt):
                issues.append("%s 同时写了「冒烟」和「五成热/还没冒烟」，前后矛盾" % sid)
            # ③ 蒸汽量要匹配火候。
            #    ⚠️ 允许「同镜两次火候变化」：淋水时还是大火（蒸汽腾起合理）→
            #    盖盖后转最小火（只能薄薄渗出）。所以只有当**蒸汽在转小火之后**
            #    才出现，或者同镜没有任何升温动作时，才算穿帮。
            has_burst = any(k in txt for k in STEAM_BURST)
            has_low = any(k in txt for k in LOWHEAT)
            # 剥掉「先大火淋水…盖盖…拧到最小火」这种先后描述
            seq_ok = any(k in txt for k in (
                "淋下一圈清水", "淋一圈", "淋水", "沿锅边", "盖上锅盖", "盖锅盖",
                "拧到最小", "拧小", "立刻盖上", "压住"))
            if has_burst and has_low and not seq_ok:
                issues.append("%s 同时写「最小火」和「蒸汽爆发/一股白汽腾起来」—— "
                              "小火焖出来的只是薄薄一层，蒸汽爆发是大火滚的（见 heat_ladder）" % sid)
            elif has_burst and has_low and seq_ok:
                # 顺序合法，但要确认「薄」和「腾起」不在同一段
                if re.search(r"(拧到最小|调至小|转小)[^.;]{0,60}(一股白汽腾起来|蒸汽腾起|白汽腾起)",
                             txt):
                    issues.append("%s 转成最小火之后又写「白汽腾起」—— "
                                  "焖的蒸汽只能是薄薄一层持续渗出（见 heat_ladder）" % sid)
        # ④ 盖盖那一镜必须交代调小火（否则观众不知道下一步是什么火）
        for i, s in enumerate(best):
            txt = (s.get("action") or "") + " " + (s.get("video_prompt") or "")
            if any(k in txt for k in LID_MIN) and any(k in txt for k in ("浇", "淋", "淋水")):
                if not any(k in txt for k in LOWHEAT + TEMP_DOWN):
                    warns.append("%s 盖上锅盖焖，但没交代把火调小——观众会不知道下一步是什么火"
                                 % s.get("id"))
                break

    # ---- 5. 台词与新信息 ----
    # 新闻播报/旁白这类「不是角色对白」的台词可以长（有字幕兜底，观众读得到）。
    # 阈值 LINE_IDEAL / LINE_RED / LONG_LINE_OK 是模块级常量（与 check_pacing 共用），
    # 这里只说明它们的来历：
    # 🔴 台词长度分三级（参考 short-drama-writer 的短剧铁律，但按本系列调过）：
    #    ≤35 字 = 舒适区（15-20 字是爽剧短打，寓言/文化题材一句话要能立住道理）
    #    36-45 字 = 偏长（还能用，配音会赶）
    #    >45 字 = 必改（一口气说不完）
    # 🔴 2026-11-12 放宽到 35/45：用户反馈「台词太低智、不够深刻、字数太少」，
    #    14 字装不下任何一句有分量的话。字数不是节奏工具，时长与台词的比值才是。
    #    35 字是舒适区，45 字是红线；一镜最多 60 字。镜头时长跟着字数涨。
    long_lines = []
    long_shots = set()
    for s in shots:
        top_spk = (s.get("speaker") or "").strip()
        # 🔴 2026-11-12：按**句**查，而不是按镜查。
        #    lines 数组格式里说话人在每条台词里；VO/旁白豁免要按句判，
        #    否则「一条旁白 + 一句对白」的镜头会被整镜当成对白来卡。
        for line, spk in shot_line_items(s):
            who = spk or top_spk
            n = len(_cn_bare(line))
            if n > LINE_RED and who not in LONG_LINE_OK:
                long_lines.append((s, n))
                long_shots.add(s.get("id"))
                issues.append("%s 台词 %d 字，超过红线 %d 字（短剧铁律：删、短、狠；"
                              "台词靠动作承载，不靠解释）"
                              % (s.get("id"), n, LINE_RED))
            elif n > LINE_IDEAL and who not in LONG_LINE_OK:
                warns.append("%s 台词 %d 字，偏长（短剧理想 ≤%d 字：删、短、狠）"
                             % (s.get("id"), n, LINE_IDEAL))
    # 超长台词占比：说明整集都在念台词
    if len(long_shots) >= 3 and len(shots) and len(long_shots) / float(len(shots)) > 0.6:
        issues.append("超长台词（>%d 字）有 %d 镜，占比 %d%% —— "
                      "台词要砍，冲突要用动作演"
                      % (LINE_RED, len(long_shots),
                         int(100 * len(long_shots) / len(shots))))
    for s in shots:
        # 🔴 同框人数：默认上限 2 人（多人同框模型容易串脸/丢人）。
        #    但**群戏镜**是另一种需求（用户明确要求「野炊来的动物要多」），
        #    这时用 shot.group_scene = true 显式声明这一镜就是群戏，放宽到 6 人。
        #    声明了就要求写清楚每个人的站位，避免模型自己分配位置。
        cast = s.get("cast") or []
        if len(cast) > 2:
            if s.get("group_scene"):
                if len(cast) > 6:
                    issues.append("%s 群戏镜同框 %d 人，超过 6 人上限" % (s.get("id"), len(cast)))
                elif not (s.get("group_note") or "").strip():
                    issues.append(
                        "%s 声明了 group_scene 但没写 group_note —— "
                        "群戏镜必须说明每个人站在哪、谁在画面中心，否则模型会自己乱排" % s.get("id"))
            else:
                issues.append("%s 同框 %d 人，超过 2 人"
                              "（群戏镜请加 group_scene=True + group_note）" % (s.get("id"), len(cast)))

    # ---- 5.5 问答闭环：谁问了，下一镜必须有人答 ----
    # ep03 实测事故：S04 羊大爷问「小伙子，你跟谁住一块啊？」，
    # 猫哥一句没答就切到下一镜（下一镜是灶间，只有猫哥一个人）——
    # 大爷问完就退场了，观众会一直等着听答案，对话悬空。
    # 判定：问句的说话人若不在下一镜的同框名单里，且下一镜说话人不是
    # 媒介角色（电视主播/画外音/电话那头），就说明**没人接这句问**。
    MEDIA_SPEAKER = ("anchor", "vo", "news", "announcer", "reporter", "tv", "radio", "phone")
    for i, s in enumerate(shots[:-1]):
        line = (s.get("line") or "").strip()
        if not _is_real_question(line):
            continue
        # 🔴 v2.0.0：**同镜内问答也算闭环**。
        #    对话喜剧里最自然的就是一问一答同框（A 问 B 答，剪在一个镜头里）。
        #    旧逻辑只看 shot["line"]（第一句）和下一镜，会把这种正常写法判成「问句悬空」。
        #    ep11 实测：31 镜里有 5 镜是一镜内问答，全被误报。
        _inlines = s.get("lines") or []
        if len(_inlines) > 1:
            _qspk = (s.get("speaker") or "").strip().lower()
            if any((_l.get("speaker") or "").strip().lower() != _qspk for _l in _inlines[1:]):
                continue
        nxt = shots[i + 1]
        spk = (s.get("speaker") or "").strip().lower()
        nspk = (nxt.get("line") is not None) and (nxt.get("speaker") or "").strip().lower() or ""
        ncast = [(n or "").strip().lower() for n in (nxt.get("cast") or [])]

        if spk in ncast:
            # 回答者在画面里 —— 再看他这句台词是不是真在应答
            if _is_answer_to(nxt.get("line"), line):
                continue
            issues.append(
                "%s 台词是问句「%s」，%s 虽然有%s在画面里，但那句台词「%s」"
                "不是对问句的回答 —— 问句被晾在一边"
                % (s.get("id"), line, nxt.get("id"), spk,
                   (nxt.get("line") or "").strip()))
            continue

        # 回答者不在下一镜画面里 —— 但如果**下一镜的台词本身就是在应答这句问**
        # （隔空回应：A 挑衅完转身走，B 下一镜回一句「就配」），这是成立的，不报。
        # 实测：ep04S02 狼兄问「你那豆角子配叫镇店菜？」，S03 猫哥只身在街上答「就配。」
        # 提问者退场了，但问句和应答紧挨着，观众完全接得上。
        nline = (nxt.get("line") or "").strip()
        if nline and _is_answer_to(nline, line):
            continue
        if nspk in MEDIA_SPEAKER:
            continue  # 电视/广播/电话那头在回应，不算悬空
        issues.append(
            "%s 台词是问句「%s」，但下一镜 %s 的画面里只有 %s（没有提问者%s），"
            "台词「%s」也没接这句问 —— 问句悬空没人接"
            % (s.get("id"), line, nxt.get("id"),
               "、".join(nxt.get("cast") or []) or "空镜",
               "" if (nxt.get("speaker") or "").strip() in
                       [c for c in (nxt.get("cast") or [])] else "（连说话人都不是问的人）",
               (nxt.get("line") or "").strip()))

    # ---- 5.6 结构级硬伤：反派来由 / 问句同题 / 突然离场又回来 ----
    # 🔴 这三类是 ep05 实测出的真问题，用户原话「情节不顺畅」——
    #    逐镜看都通，连起来看「怎么突然就…」「问的和答的不是一回事」。
    #    之前的检查只看字段完整性（because 有没有填），看不出这种结构伤。
    _check_structural_holes(shots, issues, warns, paths)

    # ---- 5.6.5 镜头覆盖体检（v2.0.0）----
    # 🔴 ep11 实测：31 镜只有 1 种景别、0 个特写、30/31 镜没运动描述。
    #    观众原话「对话的时候要有特写镜头」「镜头语言还是过于死板」
    #    「角度一会儿又变了一会儿又变了」——这三条逐镜看都合理，连起来才出事。
    #    对应 references/shot_coverage.md。
    _check_camera_coverage(shots, issues, warns, paths)

    # ---- 5.7 时长与台词字数是否匹配（v2.0.0）----
    # 🔴 ep07 事故：29 个有台词镜头，台词开口集中在 3.5-6.8 秒，
    #    前面全是无声动作，全片累计 100 多秒空等 —— 用户只说了两个字「冗长」。
    #    病根是「duration 拍脑袋给 7-9 秒」，没有跟台词字数挂钩。
    # 长镜头项目（Seedance 2.5 等 30 秒单镜模型）走另一套节奏阈值
    _pacing_mode = str((cfg.get("pacing_mode") or "")).strip().lower()
    check_pacing(shots, issues, warns, long_shot=(_pacing_mode == "long_shot"))

    # ---- 输出 ----
    print("")
    print("── 剧本逻辑自检 ──")
    print("镜头数：%d" % len(shots))
    if issues:
        print("")
        print("【必须改】")
        for x in issues:
            print("  ✗ " + x)
    if warns:
        print("")
        print("【建议确认】")
        for x in warns:
            print("  · " + x)
    if not issues and not warns:
        print("OK：因果链字段、情绪曲线、结尾高潮、台词长度、问答闭环、美食号专项、温度梯度、镜头覆盖均通过")
    print("")
    if issues:
        print("结论：%d 个必须改的问题" % len(issues))
        sys.exit(1)
    print("结论：通过（%d 条待确认）" % len(warns))


def do_staging_check(paths):
    """机位设计自检（2026-11-09 新增）。

    ep19 代码审计查出来的坑，原来 `check` 一个都查不到：
    - `scene.angles` 只查「有没有写」，不查是不是整段照抄、是不是死配置；
    - 同一镜里出现两句不同的空间锁，模型各取一半就跑偏；
    - 两个机位名对应同一句取景描述，等于一个机位起了两个名字。

    只告警、不阻断流程（老项目大量存量镜头会命中）。
    """
    story = load_json(paths["shots"], {"shots": []})
    shots = story.get("shots") or []
    if not shots:
        return
    issues = []
    by_scene = {}
    for sh in shots:
        sc = sh.get("scene") or {}
        sid = sc.get("id") or ""
        a = sc.get("angles") or {}
        if not a:
            continue
        if sid not in by_scene:
            by_scene[sid] = a
            sig = json.dumps(a, sort_keys=True, ensure_ascii=False)
            for other, oa in list(by_scene.items()):
                if other != sid and json.dumps(oa, sort_keys=True, ensure_ascii=False) == sig:
                    issues.append("%s 场景「%s」的机位描述整段照抄「%s」，换 id 没换机位"
                                  % (sh["id"], sid, other))
                    break
        # 同一场景里两个机位描述完全相同 = 机位退化
        sig2 = {}
        for ang, desc in a.items():
            s = " ".join(str(desc).split()).lower()
            if s in sig2:
                issues.append("场景「%s」机位 %s 和 %s 的取景描述完全相同"
                              % (sid, sig2[s], ang))
            sig2[s] = ang

    # 机位描述没进首帧提示词 = 死配置（板是复制来的、没重跑 scene-gen 时必然命中）
    dead = {}
    for sh in shots:
        sc = sh.get("scene") or {}
        ang = sh.get("angle") or "wide"
        desc = (sc.get("angles") or {}).get(ang) or ""
        prompt = (sh.get("frame") or {}).get("prompt") or ""
        if desc and " ".join(desc.split())[:45] not in prompt:
            dead.setdefault(ang, []).append(sh["id"])
    for ang, ids in sorted(dead.items()):
        issues.append("机位 %s 的英文描述没进任何首帧提示词（只在 scene-gen 用，%d 镜受影响）"
                      % (ang, len(ids)))

    # 同一镜两套空间锁打架
    for sh in shots:
        prompt = (sh.get("frame") or {}).get("prompt") or ""
        for key in ("Staging is fixed for the whole film",
                    "Set dressing on the table is fixed too"):
            vals, pos = [], 0
            while True:
                i = prompt.find(key, pos)
                if i < 0:
                    break
                tail = prompt[i + len(key):]
                j = tail.find(".")
                vals.append(tail[:j + 1].strip() if j >= 0 else tail.strip())
                pos = i + len(key)
            if len(set(vals)) > 1:
                issues.append("%s 同一镜有 %d 句不同的「%s」，两套空间锁打架"
                              % (sh["id"], len(set(vals)), key[:20]))

    # 家具词提醒：scene.anchor / scene.set 里写死的「木凳 / 面碗」会跟着
    # frame.prompt 进首帧，模型把它当必备家具照抄（ep19 双人镜坐下、店里出面条）。
    # skill 不能替项目改 anchor，但要把这件事在自检里点出来。
    furniture = {}
    for sh in shots:
        prompt = ((sh.get("frame") or {}).get("prompt") or "").lower()
        for kw in ("wooden stool", "matching wooden stools", "noodle bowl", "empty space"):
            if kw in prompt:
                furniture.setdefault(kw, []).append(sh["id"])
    for kw, ids in sorted(furniture.items()):
        issues.append("提示词里出现「%s」（%d 镜），会被模型当成必备家具照抄；"
                      "建议从 scene.anchor / scene.set 删掉" % (kw, len(ids)))

    if issues:
        warn("机位设计自检：发现 %d 处" % len(issues))
        for x in issues:
            warn("  ✗ " + x)
    else:
        info("机位设计自检：通过（无照抄 / 无死配置 / 无同镜冲突锁 / 无机位退化）")


def cmd_check(args):
    cfg, paths = load_project(args.dir)
    do_logic_check(cfg, paths)
    do_staging_check(paths)


# ----------------------------------------------------------------------------- auto

def cmd_auto(args):
    root = os.path.abspath(args.dir)
    if not os.path.exists(os.path.join(root, "project.json")):
        init_project(root, args.title)
    cfg, paths = load_project(root)
    require_agnes_creds(cfg)

    t0 = time.time()
    story = load_json(paths["shots"], {"shots": []})
    if args.regen_story or not story.get("shots"):
        if not args.idea:
            die("还没有镜头表，请用 --idea 提供一句话创意（或先手动写好 script/shots.json）")
        story = do_story(cfg, paths, args.idea, args.shots, args.seconds, args.title)
    else:
        info("复用已有镜头表（--regen-story 重新生成）")

    for c in story.get("characters", []):
        cdir = char_dir(paths, c["name"])
        face_ok = os.path.exists(os.path.join(cdir, "face_ref.jpg"))
        tri_ok = os.path.exists(os.path.join(cdir, "turnaround.jpg"))
        if face_ok and tri_ok:
            info("角色 %s 已存在（含三视图），跳过" % c["name"])
            continue
        if not face_ok:
            do_char_gen(cfg, paths, c["name"], c.get("desc_en") or c.get("desc") or c["name"],
                        with_turnaround=True)
        elif not tri_ok:
            make_turnaround(cfg, paths, c["name"])

    for p in story.get("props", []):
        if os.path.exists(os.path.join(paths["props"], p["name"] + ".jpg")):
            info("道具 %s 已存在，跳过" % p["name"])
            continue
        do_prop_gen(cfg, paths, p["name"], p.get("desc_en") or p.get("desc") or p["name"])

    do_scenes(cfg, paths)
    do_frames(cfg, paths)

    only = "S01" if args.only_first else None
    do_videos(cfg, paths, only=only, force=args.force, wait=True, allow_partial=True)
    # 回忆镜头不走进视频通道：直接用旧剧集的片段剪（--only-first 时也一起剪好）
    if any(s.get("reuse") for s in story["shots"]):
        do_recall(cfg, paths, force=args.force)

    if args.music:
        try:
            duration = sum(float(s.get("duration") or 8) for s in story["shots"])
            do_music(cfg, paths, duration=duration + 2,
                     caption=args.music_caption)
        except SystemExit:
            warn("配乐失败，保持无配乐")
    else:
        info("未启用配乐（加 --music 开启；通道由配置里的 music.provider 决定：comfyui / volc）")

    if args.only_first:
        info("仅生成 S01，跳过合成。验收后运行: ac.py auto <dir>（不加 --only-first）")
        return
    final = do_assemble(cfg, paths, use_subs=args.subs)
    do_audit(cfg, paths)
    info("全流程完成，用时 %.1f 分钟" % ((time.time() - t0) / 60))
    print("\n成片: " + final)


# ----------------------------------------------------------------------------- status

def cmd_status(args):
    cfg, paths = load_project(args.dir)
    shots = load_json(paths["shots"])["shots"]
    print("\n项目: %s" % cfg.get("title"))
    print("目录: %s" % paths["root"])
    print("Agnes: %s（视频）/ %s（图片）/ %s（文本）" % (
        cfg["agnes"].get("video_model"), cfg["agnes"].get("image_model"), cfg["agnes"].get("text_model")))
    print()
    print("%-6s %-8s %-10s %-10s %s" % ("镜头", "时长", "首帧", "视频", "旁白"))
    print("-" * 70)
    done_f = done_v = 0
    for s in shots:
        f = os.path.join(paths["frames"], s["id"] + ".jpg")
        c = os.path.join(paths["clips"], s["id"] + ".mp4")
        fs = "OK" if os.path.exists(f) else "-"
        cs = "OK" if os.path.exists(c) else "-"
        done_f += 1 if os.path.exists(f) else 0
        done_v += 1 if os.path.exists(c) else 0
        print("%-6s %-8s %-10s %-10s %s" % (s["id"], s.get("duration", 8), fs, cs, (s.get("line") or "")[:28]))
    print("-" * 70)
    print("首帧 %d/%d   视频 %d/%d" % (done_f, len(shots), done_v, len(shots)))
    bgm = os.path.join(paths["audio"], "bgm.mp3")
    final = os.path.join(paths["out"], "final.mp4")
    print("配乐: %s   成片: %s" % ("OK" if os.path.exists(bgm) else "-", "OK" if os.path.exists(final) else "-"))
    names = all_char_names(paths)
    if names:
        print("角色: " + ", ".join(names))
        if paths.get("cast"):
            print("共享角色库: " + paths["cast"])
    if os.path.isdir(paths["props"]):
        names = [f[:-4] for f in os.listdir(paths["props"]) if f.endswith(".jpg")]
        if names:
            print("道具: " + ", ".join(names))


# ----------------------------------------------------------------------------- setup

def cmd_setup(args):
    cfg = load_global_cfg()
    cfg.setdefault("agnes", {})
    cfg.setdefault("music", {})

    supplied = any([args.agnes_endpoint, args.agnes_key, args.agnes_video_model,
                    args.agnes_image_model, args.agnes_text_model,
                    args.agnes_video_endpoint, args.agnes_video_key,
                    args.music_endpoint, args.music_auth,
                    getattr(args, "music_provider", None),
                    getattr(args, "volc_ak", None), getattr(args, "volc_sk", None)])

    def ask(label, cur, secret=False):
        shown = ("已设置" if cur else "空") if secret else (cur or "空")
        v = input("  %s [%s]: " % (label, shown)).strip()
        return v or cur

    if supplied:
        if args.agnes_endpoint:
            cfg["agnes"]["endpoint"] = args.agnes_endpoint
        if args.agnes_key:
            cfg["agnes"]["key"] = args.agnes_key
        if args.agnes_video_model:
            cfg["agnes"]["video_model"] = args.agnes_video_model
        if args.agnes_image_model:
            cfg["agnes"]["image_model"] = args.agnes_image_model
        if args.agnes_text_model:
            cfg["agnes"]["text_model"] = args.agnes_text_model
        if args.agnes_video_endpoint:
            cfg["agnes"]["video_endpoint"] = args.agnes_video_endpoint
        if args.agnes_video_key:
            cfg["agnes"]["video_key"] = args.agnes_video_key
        if args.music_endpoint:
            cfg["music"]["endpoint"] = args.music_endpoint
        if args.music_auth:
            cfg["music"]["auth"] = args.music_auth
        if getattr(args, "music_provider", None):
            cfg["music"]["provider"] = args.music_provider
        if getattr(args, "volc_ak", None):
            cfg["music"].setdefault("volc", {})["ak"] = args.volc_ak
        if getattr(args, "volc_sk", None):
            cfg["music"].setdefault("volc", {})["sk"] = args.volc_sk
    else:
        print("配置 Agnes Clip · 平哥分享版（直接回车 = 保留当前值）\n")
        cfg["agnes"]["endpoint"] = ask("Agnes 端点", cfg["agnes"].get("endpoint") or DEFAULT_AGNES["endpoint"])
        cfg["agnes"]["key"] = ask("Agnes key", cfg["agnes"].get("key"), secret=True)
        cfg["agnes"]["video_model"] = ask("视频模型", cfg["agnes"].get("video_model") or DEFAULT_AGNES["video_model"])
        cfg["agnes"]["image_model"] = ask("图片模型", cfg["agnes"].get("image_model") or DEFAULT_AGNES["image_model"])
        cfg["agnes"]["text_model"] = ask("文本模型（写剧本）", cfg["agnes"].get("text_model") or DEFAULT_AGNES["text_model"])
        print("\n[可选] 视频专用通道（独立 key / 独立入口，只用于视频；留空 = 用上面的主 key）")
        cfg["agnes"]["video_endpoint"] = ask("视频端点", cfg["agnes"].get("video_endpoint"))
        cfg["agnes"]["video_key"] = ask("视频 key", cfg["agnes"].get("video_key"), secret=True)
        print("\n[可选] 配乐：comfyui（有显卡）或 volc（火山引擎，无卡也能跑），不需要直接回车")
        cfg["music"]["provider"] = ask("配乐通道 comfyui/volc",
                                       cfg["music"].get("provider") or "comfyui")
        if (cfg["music"].get("provider") or "").lower() in ("comfyui", "comfy", "local"):
            cfg["music"]["endpoint"] = ask("ComfyUI 端点", cfg["music"].get("endpoint"))
            cfg["music"]["auth"] = ask("Basic Auth user:pass", cfg["music"].get("auth"), secret=True)
        else:
            mvolc = cfg["music"].setdefault("volc", {})
            mvolc["ak"] = ask("火山 AccessKey", mvolc.get("ak"))
            mvolc["sk"] = ask("火山 SecretKey", mvolc.get("sk"), secret=True)

    os.makedirs(os.path.dirname(GLOBAL_CFG_PATH), exist_ok=True)
    save_json(GLOBAL_CFG_PATH, cfg)
    print("\n已写入: " + GLOBAL_CFG_PATH)
    print("这个文件只在本机，发布 skill 时不会带走任何密钥。")

    if args.check:
        for label, ep, key in (
            ("主通道", cfg["agnes"].get("endpoint"), cfg["agnes"].get("key")),
            ("视频通道", cfg["agnes"].get("video_endpoint"), cfg["agnes"].get("video_key")),
        ):
            if not ep:
                continue
            try:
                d = http_json(ep.rstrip("/") + "/models",
                              headers={"Authorization": "Bearer " + (key or "")}, timeout=15)
                ids = [m.get("id") for m in d.get("data", [])]
                print("\n%s: OK，%d 个模型" % (label, len(ids)))
                if "agnes-video-2.5-flash" in ids:
                    print("  含 agnes-video-2.5-flash ✓")
            except Exception as e:
                print("\n%s: 不通（%s）" % (label, e))
        if (cfg.get("music") or {}).get("provider") == "volc":
            r = _volc_probe(cfg)
            print("\n配乐(火山): %s %s" % ("OK" if r.get("ok") else "不通",
                                          r.get("note") or r.get("message") or ""))


# ----------------------------------------------------------------------------- config UI

CONFIG_UI_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Agnes Clip 配置</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect width='32' height='32' rx='7' fill='%232563eb'/%3E%3Ctext x='16' y='22' font-size='16' font-family='sans-serif' font-weight='bold' fill='white' text-anchor='middle'%3EA%3C/text%3E%3C/svg%3E">
<style>
  :root{--bg:#f5f6f8;--card:#fff;--text:#1c1e21;--muted:#6b7280;--line:#e5e7eb;--accent:#2563eb;--ok:#15803d;--err:#b91c1c;--warn:#b45309}
  *{box-sizing:border-box}
  body{margin:0;background:var(--bg);color:var(--text);font:14px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",sans-serif}
  .wrap{max-width:1000px;margin:0 auto;padding:24px 20px 70px}
  h1{font-size:21px;margin:0 0 3px}
  .sub{color:var(--muted);margin-bottom:16px;font-size:13px}
  .sub code{background:#eef1f5;padding:1px 5px;border-radius:4px;font-size:12px}

  /* ---- TAB ---- */
  .tabs{display:flex;gap:4px;flex-wrap:wrap;border-bottom:2px solid var(--line);margin-bottom:18px;position:sticky;top:0;background:var(--bg);z-index:20;padding-top:4px}
  .tab{border:0;background:transparent;padding:9px 15px;font:inherit;font-size:13.5px;color:var(--muted);cursor:pointer;border-bottom:2px solid transparent;margin-bottom:-2px;border-radius:6px 6px 0 0}
  .tab:hover{color:var(--text);background:#eef1f5}
  .tab.on{color:var(--accent);border-bottom-color:var(--accent);font-weight:600;background:#eaf1fe}
  .tab .dot{display:inline-block;width:6px;height:6px;border-radius:50%;background:var(--ok);margin-left:6px;vertical-align:middle}
  .tab .dot.off{background:#cbd5e1}
  .pane{display:none}
  .pane.on{display:block}

  .card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:16px 18px 14px;margin-bottom:14px}
  .card h2{font-size:15px;margin:0 0 2px;display:flex;align-items:center;gap:8px;flex-wrap:wrap}
  .tag{font-size:11px;font-weight:400;color:var(--muted);border:1px solid var(--line);border-radius:999px;padding:1px 8px;background:#fafbfc}
  .hint{color:var(--muted);font-size:12px;margin:4px 0 12px}
  .grid{display:grid;grid-template-columns:118px 1fr;gap:10px 12px;align-items:center}
  .grid.tight{grid-template-columns:1fr 1fr;gap:10px 12px;align-items:center}
  label{color:#374151;font-size:13px}
  input,select,textarea{width:100%;padding:8px 10px;border:1px solid var(--line);border-radius:8px;font:inherit;background:#fff;color:var(--text)}
  input:focus,select:focus,textarea:focus{outline:2px solid #bfdbfe;border-color:var(--accent)}
  input[readonly]{background:#f6f7f9;color:var(--muted)}
  .row{display:flex;gap:10px;flex-wrap:wrap;margin-top:12px;align-items:center}
  button{border:1px solid var(--line);background:#fff;color:var(--text);padding:8px 14px;border-radius:8px;font:inherit;cursor:pointer}
  button.primary{background:var(--accent);border-color:var(--accent);color:#fff}
  button.ghost{color:var(--muted)}
  button:hover{filter:brightness(.97)}
  .status{font-size:12px;margin-top:8px;min-height:18px}
  .ok{color:var(--ok)} .err{color:var(--err)} .muted{color:var(--muted)} .warn{color:var(--warn)}
  .hide{display:none}
  .foot{position:sticky;bottom:0;background:linear-gradient(to top,var(--bg) 72%,transparent);padding:14px 0 4px;display:flex;gap:12px;align-items:center;flex-wrap:wrap}

  /* 总览表 */
  table{width:100%;border-collapse:collapse;font-size:13px}
  th,td{text-align:left;padding:9px 10px;border-bottom:1px solid var(--line);vertical-align:top}
  th{font-size:12px;color:var(--muted);font-weight:600;background:#fafbfc;position:sticky;top:0}
  td code{font-size:12px;background:#f2f4f7;padding:1px 5px;border-radius:4px;word-break:break-all}
  .pill{display:inline-block;font-size:11px;padding:1px 8px;border-radius:999px;border:1px solid var(--line);background:#fafbfc;color:var(--muted)}
  .pill.on{color:var(--ok);border-color:#bbf7d0;background:#f0fdf4}
  .pill.off{color:#94a3b8}
  .pill.hot{color:var(--warn);border-color:#fde68a;background:#fffbeb}
  .note{font-size:12px;color:var(--muted);background:#fafbfc;border:1px solid var(--line);border-left:3px solid var(--accent);padding:8px 11px;border-radius:0 8px 8px 0;margin:10px 0}
  .kv{display:grid;grid-template-columns:150px 1fr;gap:6px 12px;font-size:13px}
  .kv b{font-weight:600;color:#374151}
</style>
</head>
<body>
<div class="wrap">
  <h1>Agnes Clip 配置</h1>
  <div class="sub">所有内容只写进本机 <code>~/.workbuddy/agnes-clip.json</code>，不会上传。带 <span class="pill hot">项目级</span> 标记的项可在每个项目开工时单独选择。</div>

  <div class="tabs" id="tabs">
    <button class="tab on" data-pane="overview">总览<span class="dot off" id="dot-overview"></span></button>
    <button class="tab" data-pane="image">生图<span class="dot off" id="dot-image"></span></button>
    <button class="tab" data-pane="text">推理 / 编剧<span class="dot off" id="dot-text"></span></button>
    <button class="tab" data-pane="video">生视频<span class="dot off" id="dot-video"></span></button>
    <button class="tab" data-pane="voice">配音</button>
    <button class="tab" data-pane="music">配乐</button>
    <button class="tab" data-pane="system">系统</button>
  </div>

  <!-- ============ 总览 ============ -->
  <div class="pane on" id="pane-overview">
    <div class="card">
      <h2>各流程 Agent 配置一览 <span class="tag">谁在干活、用哪条通道</span></h2>
      <div class="hint">这张表是本页所有配置的实时汇总。改完任一 TAB 回来刷新即可看到变化。点「保存配置」生效。</div>
      <table id="tbl-overview">
        <thead><tr><th style="width:96px">流程</th><th style="width:120px">通道</th><th style="width:150px">模型</th><th>端点</th><th style="width:110px">Key</th><th style="width:120px">备注</th></tr></thead>
        <tbody></tbody>
      </table>
    </div>
    <div class="card">
      <h2>项目级选择 <span class="tag">每个项目开工时可单独指定</span></h2>
      <div class="hint">在项目目录跑 <code>ac.py pick-image &lt;项目目录&gt;</code> 可为单个项目指定生图通道，写进该项目的 <code>project.json</code>，不影响其它项目。</div>
      <div class="grid">
        <label>当前项目</label><input id="ov-project" placeholder="填项目目录路径（例：~/projects/我的片子）">
        <label>项目出图通道</label>
        <select id="ov-project-channel">
          <option value="">（跟随全局设置）</option>
          <option value="agnes">Agnes 生图</option>
          <option value="gpt-image">GPT Image 生图</option>
          <option value="openai">自定义 OpenAI 兼容</option>
        </select>
      </div>
      <div class="row">
        <button id="ov-read">读取项目设置</button>
        <button id="ov-write">写入项目</button>
        <span class="status" id="st-ov"></span>
      </div>
    </div>
  </div>

  <!-- ============ 生图 ============ -->
  <div class="pane" id="pane-image">
    <div class="card">
      <h2>出图通道 <span class="tag">角色定妆 / 道具 / 场景板 / 首帧</span></h2>
      <div class="hint">选一个通道，下面的端点 / key / 模型都跟着切换，保存后全片生效。</div>
      <div class="grid">
        <label>通道</label>
        <select id="image-provider">
          <option value="agnes">Agnes（agnes-image-2.5-flash）</option>
          <option value="gpt-image">GPT Image（gpt-image-1 / gpt-image-2）</option>
          <option value="openai">自定义 OpenAI 兼容接口</option>
        </select>
        <label>端点</label><input id="image-endpoint" placeholder="https://apihub.agnes-ai.cn/v1">
        <label>API Key</label><input id="image-key" type="password" placeholder="cpk-... 或 sk-...">
        <label>模型</label><input id="image-model" placeholder="agnes-image-2.5-flash">
        <label>尺寸 / 比例</label>
        <div style="display:flex;gap:10px">
          <input id="image-size" placeholder="2K" style="max-width:120px">
          <input id="image-ratio" placeholder="9:16" style="max-width:120px">
        </div>
      </div>
      <div class="row"><button data-test="image">测试连接</button><span class="status" id="st-image"></span></div>
      <div class="note" id="image-note"></div>
    </div>
    <div class="card">
      <h2>备选通道地址 <span class="tag">一键填入，改完再切</span></h2>
      <div class="hint">这些是常用中转。点一下填进上面的端点 / key / 模型，key 隐藏显示。</div>
      <div class="row" id="image-presets"></div>
    </div>
  </div>

  <!-- ============ 推理 ============ -->
  <div class="pane" id="pane-text">
    <div class="card">
      <h2>推理 / 编剧 <span class="tag">写剧本、分镜、对白</span></h2>
      <div class="hint">默认用 WorkBuddy 当前会话模型，不需要任何 key。要固定用某个模型就选第二项。</div>
      <div class="grid">
        <label>来源</label>
        <select id="text-provider">
          <option value="workbuddy">WorkBuddy 默认（推荐，无需 key）</option>
          <option value="api">外部文本 API（OpenAI 兼容）</option>
        </select>
        <div id="text-fields" class="hide" style="grid-column:1/-1">
          <div class="grid">
            <label>端点</label><input id="text-endpoint" placeholder="https://.../v1">
            <label>API Key</label><input id="text-key" type="password" placeholder="sk-...">
            <label>模型</label><input id="text-model" placeholder="模型名">
          </div>
        </div>
      </div>
      <div class="row"><button data-test="text">测试连接</button><span class="status" id="st-text"></span></div>
    </div>
  </div>

  <!-- ============ 生视频 ============ -->
  <div class="pane" id="pane-video">
    <div class="card">
      <h2>生视频 <span class="tag">Agnes / 火山 Ark（Seedance）</span></h2>
      <div class="hint">视频可以单独选渠道、单独配 key。Agnes 走 apihub/api；火山 Ark（Seedance 2.5/2.0/mini/fast）走方舟端点，24h key 过期全档 401，单账号并发 1 路（tier_slots 强制 1）。</div>
      <div class="grid">
        <label>通道</label>
        <select id="video-preset">
          <option value="free">Agnes 免费通道（apihub）</option>
          <option value="paid">Agnes 付费通道（api）</option>
          <option value="ark">火山 Ark · Seedance（方舟，1 并发）</option>
          <option value="custom">自定义</option>
        </select>
        <label>端点</label><input id="video-endpoint" placeholder="https://api.agnes-ai.cn/v1 或 https://ark.cn-beijing.volces.com/api/v3">
        <label>API Key</label><input id="video-key" type="password" placeholder="sk-... / ark-...">
        <label>模型</label><input id="video-model" placeholder="agnes-video-2.5-flash 或 ep-...">
        <label>并发 / 轮询</label>
        <div style="display:flex;gap:10px">
          <input id="video-jobs" type="number" min="1" max="10" style="max-width:90px"> <span class="muted">路并发</span>
          <input id="video-poll" type="number" min="5" step="5" style="max-width:100px"> <span class="muted">秒轮询</span>
        </div>
        <label>默认时长 / 画幅</label>
        <div style="display:flex;gap:10px">
          <input id="video-seconds" type="number" min="4" max="30" style="max-width:90px"> <span class="muted">秒（Ark 支持 4–30）</span>
          <select id="video-ratio" style="max-width:140px">
            <option value="9:16">9:16 竖屏（Ark 带首帧=adaptive）</option>
            <option value="16:9">16:9 横屏</option>
            <option value="1:1">1:1 方形</option>
            <option value="4:3">4:3</option>
            <option value="3:4">3:4</option>
          </select>
        </div>
        <label>Ark 分辨率</label>
        <select id="video-ark-res" style="max-width:140px">
          <option value="480p">480p（最便宜）</option>
          <option value="720p">720p（默认）</option>
          <option value="1080p">1080p（HEVC 10-bit，浏览器可能不播）</option>
        </select>
        <label>Ark 附带音频 / 水印</label>
        <div style="display:flex;gap:10px">
          <label style="display:flex;align-items:center;gap:6px;margin:0"><input id="video-ark-audio" type="checkbox" checked> 生成同步音频</label>
          <label style="display:flex;align-items:center;gap:6px;margin:0"><input id="video-ark-wm" type="checkbox"> 水印</label>
        </div>
      </div>
      <div class="row"><button data-test="video">测试连接</button><span class="status" id="st-video"></span></div>
    </div>
    <div class="card">
      <h2>生视频·高级 <span class="tag">队列满、重试、首帧上传</span></h2>
      <div class="grid">
        <label>单次超时</label><input id="video-timeout" type="number" min="300" step="300" style="max-width:130px">
        <label>每轮重试</label><input id="video-attempts" type="number" min="1" max="20" style="max-width:130px">
        <label>总重试轮数</label><input id="video-rounds" type="number" min="1" max="200" style="max-width:130px">
        <label>首帧上传</label><input id="video-frame-upload" placeholder="留空 = 直接传 base64（推荐）">
      </div>
      <div class="hint">首帧上传命令里用 <code>{file}</code> 代表本地文件路径，命令要输出一行公网 URL。</div>
    </div>
  </div>

  <!-- ============ 配音 ============ -->
  <div class="pane" id="pane-voice">
    <div class="card">
      <h2>配音 <span class="tag">edge-tts，按角色分配音色</span></h2>
      <div class="hint">默认音色用于所有角色；可以在 <code>shots.json</code> 的角色里单独指定 <code>voice</code> 覆盖。</div>
      <div class="grid">
        <label>默认音色</label><input id="voice-default" list="voice-list" placeholder="zh-CN-XiaoxiaoNeural">
        <label>旁白音色</label><input id="voice-vo" list="voice-list" placeholder="zh-CN-YunxiNeural">
        <label>语速 / 音量</label>
        <div style="display:flex;gap:10px">
          <input id="voice-rate" placeholder="+0%" style="max-width:110px">
          <input id="voice-volume" type="number" min="0.1" max="4" step="0.1" style="max-width:110px">
        </div>
      </div>
      <datalist id="voice-list">
        <option value="zh-CN-XiaoxiaoNeural"><option value="zh-CN-YunxiNeural"><option value="zh-CN-XiaoyiNeural">
        <option value="zh-CN-YunjianNeural"><option value="zh-CN-YunyangNeural"><option value="zh-CN-XiaochenNeural">
        <option value="zh-CN-XiaohanNeural"><option value="zh-CN-liaoning-XiaobeiNeural"><option value="zh-CN-shaanxi-XiaoniNeural">
        <option value="en-US-AriaNeural"><option value="en-US-GuyNeural">
      </datalist>
      <div class="row">
        <input id="voice-sample" value="陈姐，还是一碗阳春面，不要葱。" style="flex:1;min-width:220px">
        <button id="btn-tts">试听</button>
        <span class="status" id="st-tts"></span>
      </div>
      <audio id="tts-audio" controls class="hide" style="width:100%;margin-top:10px"></audio>
    </div>
  </div>

  <!-- ============ 配乐 ============ -->
  <div class="pane" id="pane-music">
    <div class="card">
      <h2>配乐 <span class="tag">两条通道任选一条</span></h2>
      <div class="hint">有显卡走 ComfyUI（不花钱）；没卡或排队太久走火山引擎（0.002 元/秒，100 秒约两毛）。留空也能出片，只是没背景音乐。</div>
      <div class="grid">
        <label>通道</label>
        <select id="music-provider">
          <option value="comfyui">ComfyUI · MiniMax Music3（本地/远程）</option>
          <option value="volc">火山引擎 · 豆包音乐（无显卡也能跑）</option>
        </select>
      </div>
    </div>

    <div class="card" id="card-music-comfy">
      <h2>ComfyUI 参数 <span class="tag">provider = comfyui 时生效</span></h2>
      <div class="grid">
        <label>端点</label><input id="music-endpoint" placeholder="https://comfyui.example.com">
        <label>Basic Auth</label><input id="music-auth" placeholder="user:password">
      </div>
      <div class="grid" style="margin-top:10px">
        <label>UNet</label><input id="music-unet" placeholder="minimax_music3_dit_int8_convrot.safetensors">
        <label>CLIP</label><input id="music-clip" placeholder="minimax_music3_text_encoder_pruned_int8_convrot.safetensors">
        <label>VAE</label><input id="music-vae" placeholder="minimax_music3_dav.safetensors">
        <label>步数 / CFG</label>
        <div style="display:flex;gap:10px">
          <input id="music-steps" type="number" min="8" max="60" style="max-width:90px">
          <input id="music-cfg" type="number" min="0.5" max="6" step="0.1" style="max-width:90px">
        </div>
      </div>
    </div>

    <div class="card" id="card-music-volc">
      <h2>火山引擎参数 <span class="tag">provider = volc 时生效</span></h2>
      <div class="hint">AI 音乐生成（豆包音乐模型）。AK/SK 在火山控制台右上角「密钥管理」里建，建议用子账号。</div>
      <div class="grid">
        <label>AccessKey</label><input id="music-volc-ak" placeholder="AKLT...">
        <label>SecretKey</label><input id="music-volc-sk" type="password" placeholder="留空 = 保持原值">
        <label>计费入口</label>
        <select id="music-volc-action">
          <option value="GenBGMForTime">GenBGMForTime · 按时长后付费</option>
          <option value="GenBGM">GenBGM · 套餐包</option>
        </select>
        <label>模型版本</label><input id="music-volc-ver" placeholder="v5.0" style="max-width:120px">
      </div>
      <div class="hint" style="margin-top:10px">纯音乐单次上限 60 秒，更长的片子会自动分段生成再交叉淡化拼接；两个入口不互通，走错会报 200028。</div>
    </div>

    <div class="card">
      <h2>通用 <span class="tag">两条通道共用</span></h2>
      <div class="grid">
        <label>默认时长</label><input id="music-duration" type="number" min="10" step="5" style="max-width:120px">
        <label>默认提示词</label><input id="music-caption" placeholder="Cinematic instrumental score...">
      </div>
      <div class="row"><button data-test="music">测试连接</button><span class="status" id="st-music"></span></div>
    </div>
  </div>

  <!-- ============ 系统 ============ -->
  <div class="pane" id="pane-system">
    <div class="card">
      <h2>系统 <span class="tag">合成 / 字幕用的 ffmpeg</span></h2>
      <div class="grid">
        <label>ffmpeg 路径</label><input id="sys-ffmpeg" placeholder="ffmpeg">
        <label>配置文件</label><input id="sys-path" readonly class="muted">
      </div>
      <div class="hint">填 <code>ffmpeg</code> 表示用 PATH 里的；装了 imageio-ffmpeg 会自动找到。留空也能出片，只是不能用音效和字幕。</div>
    </div>
    <div class="card">
      <h2>并发与限额 <span class="tag">Agnes 账号硬限制</span></h2>
      <div class="hint">Agnes 账号最多 3 路并发、30 秒轮询一次。这两项改大了会被服务端限流或队列超时。</div>
      <div class="grid">
        <label>视频并发路数</label><input id="sys-jobs" type="number" min="1" max="10" style="max-width:130px">
        <label>轮询间隔（秒）</label><input id="sys-poll" type="number" min="5" step="5" style="max-width:130px">
      </div>
    </div>
  </div>

  <div class="foot">
    <button class="primary" id="save">保存配置</button>
    <button class="ghost" id="reload">重新读取</button>
    <span class="status" id="st-save"></span>
  </div>
</div>

<script>
const $ = (id) => document.getElementById(id);
let CFG = null;

/* 任何 JS 异常都显示出来，不要让整页变哑巴 */
window.addEventListener('error', (e) => {
  const st = document.getElementById('st-save');
  if (st) { st.className = 'status err'; st.textContent = 'JS 错误：' + (e.message || e) + '（第 ' + (e.lineno||'?') + ' 行）'; }
});
window.addEventListener('unhandledrejection', (e) => {
  const st = document.getElementById('st-save');
  if (st) { st.className = 'status err'; st.textContent = '异步错误：' + ((e.reason && e.reason.message) || e.reason); }
});

/* ---- TAB 切换 ---- */
document.querySelectorAll('.tab').forEach(t=>{
  t.addEventListener('click',()=>{
    document.querySelectorAll('.tab').forEach(x=>x.classList.remove('on'));
    document.querySelectorAll('.pane').forEach(x=>x.classList.remove('on'));
    t.classList.add('on');
    $('pane-'+t.dataset.pane).classList.add('on');
    if(t.dataset.pane==='overview') renderOverview();
  });
});

/* ---- 出图通道预设 ---- */
const IMAGE_PRESETS = [
  {name:'Agnes 2.5', provider:'agnes', endpoint:'https://apihub.agnes-ai.cn/v1', model:'agnes-image-2.5-flash', size:'2K'},
  {name:'GPT Image 1', provider:'gpt-image', endpoint:'https://api.openai.com/v1', model:'gpt-image-1', size:'1024x1536'},
  {name:'GPT Image 2', provider:'gpt-image', endpoint:'https://api.openai.com/v1', model:'gpt-image-2', size:'1024x1536'},
  {name:'自定义中转', provider:'gpt-image', endpoint:'', model:'gpt-image-1', size:'1024x1536'},
];
function renderImagePresets(){
  const box = $('image-presets'); box.innerHTML='';
  IMAGE_PRESETS.forEach(p=>{
    const b=document.createElement('button');
    b.textContent=p.name;
    b.title=p.endpoint+'  ·  '+p.model;
    b.addEventListener('click',()=>{
      $('image-provider').value=p.provider;
      $('image-endpoint').value=p.endpoint;
      $('image-model').value=p.model;
      $('image-size').value=p.size;
      syncImageNote();
      say('st-image',true,'已填入 '+p.name+'，key 请自行补上后点「保存配置」');
    });
    box.appendChild(b);
  });
}
const IMAGE_NOTE = {
  'agnes':'Agnes 生图：支持多张参考图（首帧要锁人脸 + 场景板时必须用它）。',
  'gpt-image':'GPT Image 生图：质量高、人物一致性更稳，支持多图参考；尺寸用 1024x1536 这类像素值，不是 2K。',
  'openai':'自定义 OpenAI 兼容生图接口：端点要带 /v1，模型名按对方文档填。',
};
function syncImageNote(){ $('image-note').textContent = IMAGE_NOTE[$('image-provider').value] || ''; }

function fill(cfg){
  CFG = cfg;
  const t = cfg.text || {}, img = cfg.image || {}, v = cfg.video || {};
  const vo = cfg.voices || {}, mu = cfg.music || {}, sy = cfg.system || {};
  $('text-provider').value = t.provider || 'workbuddy';
  $('text-endpoint').value = t.endpoint || '';
  $('text-key').value = t.key || '';
  $('text-model').value = t.model || '';
  $('image-provider').value = img.provider || 'agnes';
  $('image-endpoint').value = img.endpoint || '';
  $('image-key').value = img.key || '';
  $('image-model').value = img.model || '';
  $('image-size').value = img.size || '2K';
  $('image-ratio').value = img.ratio || '9:16';
  $('video-preset').value = v.preset || 'free';
  $('video-endpoint').value = v.endpoint || '';
  $('video-key').value = v.key || '';
  $('video-model').value = v.model || '';
  const va = v.ark || {};
  $('video-ark-res').value = va.resolution || '720p';
  $('video-ark-audio').checked = (va.generate_audio !== false);
  $('video-ark-wm').checked = (va.watermark === true);
  $('video-jobs').value = v.jobs || 3;
  $('video-poll').value = v.poll || 30;
  $('video-seconds').value = v.seconds || 8;
  $('video-ratio').value = v.ratio || '9:16';
  $('video-timeout').value = v.timeout || 7200;
  $('video-attempts').value = v.attempts || 3;
  $('video-rounds').value = v.rounds || 40;
  $('video-frame-upload').value = v.frame_upload || '';
  $('voice-default').value = vo.default || '';
  $('voice-vo').value = vo.VO || '';
  $('voice-rate').value = vo.rate || '+0%';
  $('voice-volume').value = vo.volume || 1.6;
  $('music-provider').value = mu.provider || 'comfyui';
  $('music-endpoint').value = mu.endpoint || '';
  $('music-auth').value = mu.auth || '';
  $('music-unet').value = mu.unet || '';
  $('music-clip').value = mu.clip || '';
  $('music-vae').value = mu.vae || '';
  $('music-steps').value = mu.steps || 28;
  $('music-cfg').value = mu.cfg || 1.8;
  const mv = mu.volc || {};
  $('music-volc-ak').value = mv.ak || '';
  $('music-volc-sk').value = mv.sk || '';
  $('music-volc-action').value = mv.action || 'GenBGMForTime';
  $('music-volc-ver').value = mv.model_version || 'v5.0';
  $('music-duration').value = mu.duration || 100;
  $('music-caption').value = mu.caption || '';
  $('sys-ffmpeg').value = sy.ffmpeg || 'ffmpeg';
  $('sys-path').value = sy.config_path || '';
  $('sys-jobs').value = v.jobs || 3;
  $('sys-poll').value = v.poll || 30;
  toggle(); syncMusicProvider(); syncImageNote(); renderImagePresets(); renderOverview();
}
function syncMusicProvider(){
  const p = $('music-provider').value;
  $('card-music-comfy').classList.toggle('hide', p !== 'comfyui');
  $('card-music-volc').classList.toggle('hide', p !== 'volc');
}
$('music-provider').addEventListener('change', syncMusicProvider);
function toggle(){
  $('text-fields').classList.toggle('hide', $('text-provider').value === 'workbuddy');
}
function num(id, dflt){ const n = parseFloat($(id).value); return isNaN(n) ? dflt : n; }
function collect(){
  return {
    text:{provider:$('text-provider').value, endpoint:$('text-endpoint').value.trim(), key:$('text-key').value.trim(), model:$('text-model').value.trim()},
    image:{provider:$('image-provider').value, endpoint:$('image-endpoint').value.trim(), key:$('image-key').value.trim(), model:$('image-model').value.trim(), size:$('image-size').value.trim(), ratio:$('image-ratio').value.trim()},
    video:{preset:$('video-preset').value, endpoint:$('video-endpoint').value.trim(), key:$('video-key').value.trim(), model:$('video-model').value.trim(),
           jobs:num('video-jobs',3), poll_interval:num('video-poll',30), seconds:num('video-seconds',8), ratio:$('video-ratio').value,
           timeout:num('video-timeout',7200), attempts:num('video-attempts',3), rounds:num('video-rounds',40),
           frame_upload:$('video-frame-upload').value.trim(),
           ark:{resolution:$('video-ark-res').value,
                generate_audio:($('video-ark-audio').checked?true:false),
                watermark:($('video-ark-wm').checked?true:false)}},
    voices:{default:$('voice-default').value.trim(), VO:$('voice-vo').value.trim(), rate:$('voice-rate').value.trim(), volume:num('voice-volume',1.6)},
    music:{provider:$('music-provider').value, endpoint:$('music-endpoint').value.trim(), auth:$('music-auth').value.trim(), unet:$('music-unet').value.trim(), clip:$('music-clip').value.trim(), vae:$('music-vae').value.trim(),
           steps:num('music-steps',28), cfg:num('music-cfg',1.8), duration:num('music-duration',100), caption:$('music-caption').value.trim(),
           volc:{ak:$('music-volc-ak').value.trim(), sk:$('music-volc-sk').value.trim(), action:$('music-volc-action').value, model_version:$('music-volc-ver').value.trim()}},
    system:{ffmpeg:$('sys-ffmpeg').value.trim()}
  };
}
function say(id, ok, msg){ const e=$(id); e.className='status '+(ok?'ok':'err'); e.textContent=msg; }

/* ---- 总览表 ---- */
function mask(k){
  if(!k) return '—';
  return k.length>10 ? k.slice(0,6)+'…'+k.slice(-4) : '（短）';
}
function renderOverview(){
  const c = collect();
  const rows = [
    ['出图', c.image.provider, c.image.model, c.image.endpoint, c.image.key, c.image.size+' / '+c.image.ratio, 'image'],
    ['推理/编剧', c.text.provider==='workbuddy'?'workbuddy':'api', c.text.model||'（会话模型）', c.text.endpoint||'—', c.text.key, 'OpenAI 兼容', 'text'],
    ['生视频', c.video.preset, c.video.model, c.video.endpoint, c.video.key, c.video.jobs+' 路 / '+(c.video.poll_interval||30)+'s', 'video'],
    ['配音', 'edge-tts', $('voice-default').value, '本机', '', $('voice-rate').value, null],
    ['配乐', c.music.provider==='volc' ? 'volc' : 'comfyui',
     c.music.provider==='volc' ? ('豆包音乐 '+(c.music.volc.model_version||'v5.0'))
       : ($('music-unet').value ? 'MiniMax Music3' : ''),
     c.music.provider==='volc' ? 'open.volcengineapi.com' : c.music.endpoint,
     c.music.provider==='volc' ? c.music.volc.ak : c.music.auth,
     c.music.provider==='volc' ? (c.music.volc.action||'GenBGMForTime') : ($('music-steps').value+' 步'), null],
    ['视频首帧', c.video.frame_upload? '上传命令':'base64 直传', '—', '—', '', c.video.frame_upload?'已配置':'推荐', null],
  ];
  const tb = document.querySelector('#tbl-overview tbody');
  tb.innerHTML='';
  rows.forEach(r=>{
    const tr=document.createElement('tr');
    tr.innerHTML = '<td><b>'+r[0]+'</b></td>'
      + '<td><span class="pill '+(r[1]?'on':'off')+'">'+esc(r[1]||'—')+'</span></td>'
      + '<td><code>'+esc(r[2]||'—')+'</code></td>'
      + '<td><code>'+esc(r[3]||'—')+'</code></td>'
      + '<td><code>'+esc(mask(r[4]))+'</code></td>'
      + '<td class="muted">'+esc(r[5])+'</td>';
    tb.appendChild(tr);
  });
  // TAB 上的状态点
  const dots = {image:c.image.endpoint&&c.image.key, text:true, video:c.video.endpoint&&c.video.key};
  for(const k in dots){ const d=$('dot-'+k); if(d) d.classList.toggle('off', !dots[k]); }
  const d0=$('dot-overview'); if(d0) d0.classList.remove('off');
}
function esc(s){ return String(s==null?'':s).replace(/[&<>"]/g, c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c])); }

/* ---- 项目级通道 ---- */
$('ov-read').addEventListener('click', async ()=>{
  const dir=$('ov-project').value.trim();
  if(!dir){ say('st-ov',false,'先填项目目录'); return; }
  try{
    const r=await fetch('/api/project?dir='+encodeURIComponent(dir));
    const d=await r.json();
    if(!d.ok){ say('st-ov',false,d.message||'读取失败'); return; }
    $('ov-project-channel').value=d.channel||'';
    say('st-ov',true,'已读取：'+(d.channel||'（跟随全局）'));
  }catch(e){ say('st-ov',false,'请求失败：'+e); }
});
$('ov-write').addEventListener('click', async ()=>{
  const dir=$('ov-project').value.trim();
  if(!dir){ say('st-ov',false,'先填项目目录'); return; }
  try{
    const r=await fetch('/api/project',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({dir:dir, channel:$('ov-project-channel').value})});
    const d=await r.json();
    if(d.ok){ say('st-ov',true,'已写入：'+dir); } else { say('st-ov',false,d.message||'写入失败'); }
  }catch(e){ say('st-ov',false,'请求失败：'+e); }
});

/* ---- 测试 ---- */
async function test(kind){
  const st = 'st-'+kind; say(st,true,'测试中…');
  try{
    const r = await fetch('/api/test',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({kind, config:collect()})});
    const d = await r.json();
    if(d.ok){ say(st,true,'连接成功' + (d.count!=null?('，'+d.count+' 个模型'):'') + (d.has_model===false?'（未找到指定模型）':'') + (d.note?('；'+d.note):'')); }
    else { say(st,false,'失败：'+(d.message||'未知错误')); }
  }catch(e){ say(st,false,'请求失败：'+e); }
}
document.querySelectorAll('[data-test]').forEach(b=>b.addEventListener('click',()=>test(b.dataset.test)));
$('text-provider').addEventListener('change', toggle);
$('image-provider').addEventListener('change', syncImageNote);
$('video-preset').addEventListener('change', ()=>{
  const v=$('video-preset').value;
  if(v==='free'){ $('video-endpoint').value='https://apihub.agnes-ai.cn/v1'; }
  if(v==='paid'){ $('video-endpoint').value='https://api.agnes-ai.cn/v1'; }
  if(v==='ark'){
    $('video-endpoint').value='https://ark.cn-beijing.volces.com/api/v3';
    $('video-model').value='ep-20261106154430-877sp';
    // 并发强制 1 路（火山平台硬约束）
    $('video-jobs').value = 1;
  }
  if(v==='custom'){ $('video-endpoint').value=''; }
});
$('btn-tts').addEventListener('click', async ()=>{
  say('st-tts',true,'合成中…');
  $('tts-audio').classList.add('hide');
  try{
    const r = await fetch('/api/tts',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({voice:$('voice-default').value.trim(), rate:$('voice-rate').value.trim(),
                           volume:num('voice-volume',1.6), text:$('voice-sample').value})});
    if(!r.ok){ const d = await r.json().catch(()=>({message:'HTTP '+r.status})); say('st-tts',false,'失败：'+(d.message||'')); return; }
    const buf = await r.arrayBuffer();
    const url = URL.createObjectURL(new Blob([buf],{type:'audio/mpeg'}));
    const a = $('tts-audio'); a.src = url; a.classList.remove('hide'); a.play();
    say('st-tts',true,'好了，点播放听一下');
  }catch(e){ say('st-tts',false,'失败：'+e); }
});
$('save').addEventListener('click', async ()=>{
  say('st-save',true,'保存中…');
  const r = await fetch('/api/config',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(collect())});
  const d = await r.json();
  if(d.ok){ say('st-save',true,'已保存到 ' + ($('sys-path').value || '~/.workbuddy/agnes-clip.json')); renderOverview(); }
  else { say('st-save',false,'保存失败：'+(d.message||'')); }
});
$('reload').addEventListener('click', ()=>{
  fetch('/api/config').then(r=>r.json()).then(fill).then(()=>say('st-save',true,'已重新读取'));
});
fetch('/api/config').then(r=>r.json()).then(fill).catch(()=>say('st-save',false,'读取配置失败'));
fetch('/api/context').then(r=>r.json()).then(c=>{
  if(c && c.dir){ $('ov-project').value = c.dir; }
}).catch(()=>{});
</script>
</body>
</html>
"""


def _detect_preset(ep):
    """从端点反推视频通道类型，界面上回显正确的下拉项。"""
    e = (ep or "").lower()
    if "apihub" in e:
        return "free"
    if "api.agnes-ai" in e:
        return "paid"
    return "custom" if e else "free"


def _ui_public(cfg):
    a = cfg.get("agnes") or {}
    t = cfg.get("text") or {}
    v = cfg.get("video") or {}
    img = cfg.get("image") or {}
    vo = cfg.get("voices") or {}
    mu = cfg.get("music") or {}
    return {
        "text": {
            "provider": t.get("provider") or "workbuddy",
            "endpoint": t.get("endpoint") or "",
            "key": t.get("key") or "",
            "model": t.get("model") or (a.get("text_model") or ""),
        },
        "image": {
            "provider": img.get("provider") or "agnes",
            "endpoint": img.get("endpoint") or a.get("endpoint") or "",
            "key": img.get("key") or a.get("key") or "",
            "model": img.get("model") or a.get("image_model") or "agnes-image-2.5-flash",
            "size": img.get("size") or a.get("image_size") or "2K",
            "ratio": img.get("ratio") or a.get("image_ratio") or "9:16",
        },
        "video": {
            "preset": v.get("preset") or _detect_preset(v.get("endpoint") or a.get("video_endpoint") or a.get("endpoint")),
            "endpoint": v.get("endpoint") or a.get("video_endpoint") or a.get("endpoint") or "",
            "key": v.get("key") or a.get("video_key") or a.get("key") or "",
            "model": v.get("model") or a.get("video_model") or "agnes-video-2.5-flash",
            "jobs": v.get("jobs") or a.get("jobs") or 3,
            "poll": v.get("poll_interval") or a.get("poll_interval") or 30,
            "seconds": v.get("seconds") or a.get("seconds") or 8,
            "ratio": v.get("ratio") or a.get("aspect_ratio") or "9:16",
            "timeout": v.get("timeout") or a.get("timeout") or 7200,
            "attempts": v.get("attempts") or a.get("submit_attempts") or 3,
            "rounds": v.get("rounds") or a.get("submit_rounds") or 40,
            "frame_upload": v.get("frame_upload") if v.get("frame_upload") is not None
                            else (a.get("frame_upload") or ""),
            "ark": (v.get("ark") or {}),
        },
        "voices": {
            "default": vo.get("default") or DEFAULT_VOICES["default"],
            "VO": vo.get("VO") or DEFAULT_VOICES["VO"],
            "rate": vo.get("rate") or DEFAULT_VOICES["rate"],
            "volume": vo.get("volume") or DEFAULT_VOICES["volume"],
        },
        "music": {
            "provider": mu.get("provider") or DEFAULT_MUSIC["provider"],
            "endpoint": mu.get("endpoint") or "",
            "auth": mu.get("auth") or "",
            "unet": mu.get("unet") or DEFAULT_MUSIC["unet"],
            "clip": mu.get("clip") or DEFAULT_MUSIC["clip"],
            "vae": mu.get("vae") or DEFAULT_MUSIC["vae"],
            "steps": mu.get("steps") or DEFAULT_MUSIC["steps"],
            "cfg": mu.get("cfg") or DEFAULT_MUSIC["cfg"],
            "duration": mu.get("duration") or DEFAULT_MUSIC["duration"],
            "caption": mu.get("caption") if mu.get("caption") is not None else DEFAULT_MUSIC["caption"],
            "volc": _volc_cfg(cfg),
        },
        "system": {
            "ffmpeg": cfg.get("ffmpeg") or "ffmpeg",
            "config_path": GLOBAL_CFG_PATH,
        },
    }


def _ui_merge(cfg, data):
    out = json.loads(json.dumps(cfg or {}))
    for k in ("agnes", "text", "video", "image", "voices", "music"):
        out.setdefault(k, {})
    out["text"].update({
        "provider": ((data.get("text") or {}).get("provider") or "workbuddy").strip(),
        "endpoint": ((data.get("text") or {}).get("endpoint") or "").strip(),
        "key": ((data.get("text") or {}).get("key") or "").strip(),
        "model": ((data.get("text") or {}).get("model") or "").strip(),
    })
    img = data.get("image") or {}
    out["image"]["provider"] = (img.get("provider") or out["image"].get("provider") or "agnes").strip()
    if img.get("endpoint"):
        out["image"]["endpoint"] = img["endpoint"].strip()
        # 只在走 Agnes 出图时才同步主地址；切到 gpt-image 时不能覆盖 agnes.endpoint
        # （那是文本/视频也在用的主端点，覆盖了会把推理和视频一起带偏）
        if out["image"]["provider"] == "agnes":
            out["agnes"]["endpoint"] = img["endpoint"].strip()
    if img.get("key"):
        out["image"]["key"] = img["key"].strip()
        if out["image"]["provider"] == "agnes":
            out["agnes"]["key"] = img["key"].strip()
    if img.get("model"):
        out["image"]["model"] = img["model"].strip()
        if out["image"]["provider"] == "agnes":
            out["agnes"]["image_model"] = img["model"].strip()
    if img.get("size"):
        out["image"]["size"] = img["size"].strip()
        if out["image"]["provider"] == "agnes":
            out["agnes"]["image_size"] = img["size"].strip()
    if img.get("ratio"):
        out["image"]["ratio"] = img["ratio"].strip()
        if out["image"]["provider"] == "agnes":
            out["agnes"]["image_ratio"] = img["ratio"].strip()

    v = data.get("video") or {}
    out["video"]["preset"] = (v.get("preset") or "").strip()
    out["video"]["endpoint"] = (v.get("endpoint") or "").strip()
    out["video"]["key"] = (v.get("key") or "").strip()
    out["video"]["model"] = (v.get("model") or "").strip()
    out["video"]["jobs"] = max(1, int(v.get("jobs") or 3))
    out["video"]["poll_interval"] = max(5.0, float(v.get("poll_interval") or 30))
    # 🔴 v2.2.0：Ark 通道支持 30s，Agnes 保持 12s 上限
    _is_ark = ("ark" in (out["video"].get("endpoint") or "").lower()
               or out["video"].get("model","").startswith(("ep-", "cgt-")))
    _sec_cap = 30 if _is_ark else 12
    out["video"]["seconds"] = max(4, min(_sec_cap, float(v.get("seconds") or 8)))
    out["video"]["ratio"] = (v.get("ratio") or "9:16").strip()
    out["video"]["timeout"] = max(300, float(v.get("timeout") or 7200))
    out["video"]["attempts"] = max(1, int(v.get("attempts") or 3))
    out["video"]["rounds"] = max(1, int(v.get("rounds") or 40))
    out["video"]["frame_upload"] = (v.get("frame_upload") or "").strip()
    # 🔴 v2.2.0：Ark 默认参数块（分辨率 / 音频 / 水印 / 并发）
    va = v.get("ark") or {}
    out.setdefault("video", {})["ark"] = {
        "endpoint": out["video"]["endpoint"],
        "key": out["video"]["key"],
        "model": out["video"]["model"],
        "resolution": str(va.get("resolution") or "720p").strip().lower(),
        "generate_audio": bool(va.get("generate_audio", True)),
        "watermark": bool(va.get("watermark", False)),
    }
    # 同步到 agnes 老字段，保证脚本各处读到的是同一份
    if out["video"]["endpoint"]:
        out["agnes"]["video_endpoint"] = out["video"]["endpoint"]
    if out["video"]["key"]:
        out["agnes"]["video_key"] = out["video"]["key"]
    if out["video"]["model"]:
        out["agnes"]["video_model"] = out["video"]["model"]
    out["agnes"]["jobs"] = out["video"]["jobs"]
    out["agnes"]["poll_interval"] = out["video"]["poll_interval"]
    out["agnes"]["seconds"] = str(int(out["video"]["seconds"]))
    out["agnes"]["aspect_ratio"] = out["video"]["ratio"]
    out["agnes"]["timeout"] = out["video"]["timeout"]
    out["agnes"]["submit_attempts"] = out["video"]["attempts"]
    out["agnes"]["submit_rounds"] = out["video"]["rounds"]
    out["agnes"]["frame_upload"] = out["video"]["frame_upload"]
    # 🔴 自动给 Ark 档补 tier_slots：并发 = 1（平台硬约束）
    # 只在 tier 里有 ep-/cgt-/ark.cn-beijing 的条目时追加，不覆盖用户显式设置
    _ark_idxs = [i for i, t in enumerate(out["video"].get("tiers") or [])
                 if _tier_is_ark(t)]
    if _ark_idxs:
        ts = out["video"].setdefault("tier_slots", {})
        for i in _ark_idxs:
            # 已有配置（哪怕用户写错）不动，只补 0 值或没配的
            if i not in ts or ts.get(str(i)) in (0, None):
                ts[str(i)] = 1

    vo = data.get("voices") or {}
    out["voices"].update({
        "default": (vo.get("default") or DEFAULT_VOICES["default"]).strip(),
        "VO": (vo.get("VO") or DEFAULT_VOICES["VO"]).strip(),
        "rate": (vo.get("rate") or DEFAULT_VOICES["rate"]).strip(),
        "volume": float(vo.get("volume") or DEFAULT_VOICES["volume"]),
    })
    mu = data.get("music") or {}
    out["music"].update({
        "provider": (mu.get("provider") or out["music"].get("provider") or "comfyui").strip(),
        "endpoint": (mu.get("endpoint") or "").strip(),
        "auth": (mu.get("auth") or "").strip(),
        "unet": (mu.get("unet") or DEFAULT_MUSIC["unet"]).strip(),
        "clip": (mu.get("clip") or DEFAULT_MUSIC["clip"]).strip(),
        "vae": (mu.get("vae") or DEFAULT_MUSIC["vae"]).strip(),
        "steps": max(8, int(mu.get("steps") or DEFAULT_MUSIC["steps"])),
        "cfg": float(mu.get("cfg") or DEFAULT_MUSIC["cfg"]),
        "duration": max(10, float(mu.get("duration") or DEFAULT_MUSIC["duration"])),
        "caption": (mu.get("caption") or DEFAULT_MUSIC["caption"]).strip(),
    })
    mv = mu.get("volc") or {}
    old_v = (out["music"].get("volc") or {})
    out["music"]["volc"] = dict(DEFAULT_MUSIC["volc"], **old_v)
    if (mv.get("ak") or "").strip():
        out["music"]["volc"]["ak"] = mv["ak"].strip()
    # SK 输入框留空 = 保留原值，避免每次保存都得重填
    if (mv.get("sk") or "").strip():
        out["music"]["volc"]["sk"] = mv["sk"].strip()
    if mv.get("action"):
        out["music"]["volc"]["action"] = mv["action"].strip()
    if (mv.get("model_version") or "").strip():
        out["music"]["volc"]["model_version"] = mv["model_version"].strip()
    sy = data.get("system") or {}
    ff = (sy.get("ffmpeg") or "").strip()
    out["ffmpeg"] = ff or "ffmpeg"
    return out


def _volc_probe(cfg):
    """用 QuerySong 打一个空任务：签名对不对能立刻看出来，业务报「任务不存在」反而是通的。"""
    vc = _volc_cfg(cfg)
    if not (vc.get("ak") and vc.get("sk")):
        return {"ok": False, "message": "没填 AccessKey / SecretKey（火山控制台右上角「密钥管理」新建）"}
    payload = json.dumps({"TaskID": "agnes-clip-connect-test"}, ensure_ascii=False).encode("utf-8")
    try:
        headers, query = _volc_sign(vc, payload, "QuerySong", vc.get("api_version") or "2024-08-12")
        url = "https://%s/?%s" % (vc.get("host") or "open.volcengineapi.com", query)
        req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                body = json.loads(r.read().decode("utf-8", "ignore"))
        except urllib.error.HTTPError as e:
            body = json.loads(e.read().decode("utf-8", "ignore") or "{}")
    except Exception as e:
        return {"ok": False, "message": "连不上火山 OpenAPI：%s" % str(e)[:160]}
    meta = body.get("ResponseMetadata") or {}
    err = meta.get("Error") or {}
    code = str(err.get("Code") or "")
    if any(t in code for t in ("Signature", "AccessKey", "Credential", "AuthFailure", "InvalidCredential")):
        return {"ok": False, "message": "签名/密钥不通过：%s %s" % (code, err.get("Message") or "")}
    return {"ok": True,
            "note": "AK/SK 签名通过 · %s" % (code or ("RequestId " + str(meta.get("RequestId") or "")[:12]))}


def _ui_test(data):
    kind = (data.get("kind") or "").lower()
    cfg = data.get("config") or {}
    if kind == "text" and ((cfg.get("text") or {}).get("provider") or "workbuddy") == "workbuddy":
        return {"ok": True, "message": "WorkBuddy 默认，无需测试"}
    if kind == "music":
        mu = cfg.get("music") or {}
        if (mu.get("provider") or "comfyui").strip().lower() in ("volc", "volcengine", "doubao", "ark"):
            return _volc_probe(cfg)
        ep = (mu.get("endpoint") or "").strip().rstrip("/")
        auth = (mu.get("auth") or "").strip()
        if not ep:
            return {"ok": False, "message": "未填配乐端点（不填也能出片，只是没背景音乐）"}
        try:
            headers = {}
            if auth:
                headers["Authorization"] = "Basic " + base64.b64encode(auth.encode()).decode()
            req = urllib.request.Request(ep + "/system_stats", headers=headers)
            with urllib.request.urlopen(req, timeout=15) as r:
                body = r.read().decode("utf-8", "ignore")[:200]
            return {"ok": True, "note": "ComfyUI 已响应"}
        except Exception as e:
            return {"ok": False, "message": str(e)[:200]}
    if kind == "text":
        ep = ((cfg.get("text") or {}).get("endpoint") or "").strip()
        key = ((cfg.get("text") or {}).get("key") or "").strip()
        model = ((cfg.get("text") or {}).get("model") or "").strip()
    elif kind == "image":
        ep = ((cfg.get("image") or {}).get("endpoint") or "").strip()
        key = ((cfg.get("image") or {}).get("key") or "").strip()
        model = ((cfg.get("image") or {}).get("model") or "").strip()
    else:
        ep = ((cfg.get("video") or {}).get("endpoint") or "").strip()
        key = ((cfg.get("video") or {}).get("key") or "").strip()
        model = ((cfg.get("video") or {}).get("model") or "").strip()
        # 🔴 v2.2.0：若该档走 Ark（Seedance），走 GET /api/v3/models（Bearer 鉴权即可），
        # 不烧钱。视频通道里同时挂 Ark + Agnes 时，这里按 ep 端点识别。
        low = ep.lower()
        if ("ark.cn-beijing.volces.com" in low or "ark.ap-southeast.bytepluses.com" in low
                or "ark.cn-shanghai.volces.com" in low):
            try:
                d = http_json(ep.rstrip("/") + "/models",
                              headers={"Authorization": "Bearer " + key}, timeout=15)
                ids = [m.get("id") for m in (d.get("data") or []) if m.get("id")]
                # 推理接入点 id（ep-xxx）也算合法；模型名也要能匹配到
                has = None
                if model:
                    low_m = model.strip().lower()
                    has = any(str(x).lower() == low_m for x in ids) or \
                          any(str(x).startswith(low_m[:8]) for x in ids)
                return {"ok": True, "count": len(ids), "has_model": has,
                        "note": "Ark（火山方舟）端点连通", "models": ids[:12]}
            except Exception as e:
                return {"ok": False, "message": "Ark 端点不通（24h key 可能已过期）：" + str(e)[:200]}
    if not ep:
        return {"ok": False, "message": "端点为空"}
    try:
        d = http_json(ep.rstrip("/") + "/models",
                      headers={"Authorization": "Bearer " + key}, timeout=15)
        ids = [m.get("id") for m in d.get("data", [])]
        has = (model in ids) if model else None
        return {"ok": True, "count": len(ids), "has_model": has, "models": ids[:12]}
    except Exception as e:
        return {"ok": False, "message": str(e)[:200]}


def _ui_tts(data):
    """试听：用当前填的音色合成一句，返回 mp3 字节。"""
    if not have_edge_tts():
        raise RuntimeError("未安装 edge-tts（pip install edge-tts）")
    voice = (data.get("voice") or DEFAULT_VOICES["default"]).strip()
    rate = (data.get("rate") or "+0%").strip()
    text = (data.get("text") or "这是一句试听。").strip()[:120]
    import tempfile
    fd, tmp = tempfile.mkstemp(suffix=".mp3")
    os.close(fd)
    try:
        cmd = [sys.executable, "-m", "edge_tts", "--voice", voice,
               "--text", text, "--write-media", tmp]
        if rate:
            cmd += ["--rate=%s" % rate]  # 同上：-10% 不能被当成选项
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=300)
        if p.returncode != 0 or not os.path.exists(tmp):
            raise RuntimeError(p.stderr.decode("utf-8", "ignore")[-200:] or "合成失败")
        with open(tmp, "rb") as f:
            return f.read()
    finally:
        try:
            os.remove(tmp)
        except Exception:
            pass


def _ui_project_read(directory):
    """读某个项目的出图通道设置。"""
    d = (directory or "").strip()
    if not d:
        return {"ok": True, "channel": "", "exists": False}
    d = os.path.abspath(os.path.expanduser(d))
    pj = os.path.join(d, "project.json")
    if not os.path.exists(pj):
        return {"ok": True, "channel": "", "exists": False}
    pj = load_json(pj, {})
    return {"ok": True, "channel": (pj.get("image_channel") or ""), "exists": True,
            "title": pj.get("title") or os.path.basename(d)}


def _ui_project_write(directory, channel):
    """把出图通道写进某个项目的 project.json。"""
    d = (directory or "").strip()
    if not d:
        raise ValueError("没有填项目目录")
    d = os.path.abspath(os.path.expanduser(d))
    if not os.path.isdir(d):
        raise ValueError("目录不存在：" + d)
    pj_path = os.path.join(d, "project.json")
    pj = load_json(pj_path, {}) if os.path.exists(pj_path) else {}
    if channel:
        pj["image_channel"] = channel
    else:
        pj.pop("image_channel", None)
    save_json(pj_path, pj)
    return {"ok": True, "channel": channel, "path": pj_path}


def cmd_pick_image(args):
    """给单个项目指定出图通道（不���全局配置）。"""
    cfg, paths = load_project(args.dir)
    pj_path = os.path.join(paths["root"], "project.json")
    pj = load_json(pj_path, {}) if os.path.exists(pj_path) else {}
    if args.channel:
        pj["image_channel"] = args.channel.strip()
    else:
        pj.pop("image_channel", None)
    save_json(pj_path, pj)
    if args.channel:
        info("%s 的出图通道已设为：%s" % (paths["root"], args.channel))
    else:
        info("%s 的出图通道已清除（跟随全局设置）" % paths["root"])
    # 列出该通道可用的模型，方便确认 key 有没有这个通道的权限
    ch = args.channel or ((cfg.get("image") or {}).get("provider") or "agnes")
    img = cfg.get("image") or {}
    info("当前通道：%s  端点：%s  模型：%s" % (ch, img.get("endpoint") or "-", img.get("model") or "-"))


def cmd_config_ui(args):
    import http.server
    import webbrowser

    cfg = load_global_cfg()
    allowed_ports = {int(getattr(args, "port", 0) or 8765)}

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype="application/json"):
            data = body.encode("utf-8") if isinstance(body, str) else body
            self.send_response(code)
            self.send_header("Content-Type", ctype + "; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path in ("/", "/index.html"):
                self._send(200, CONFIG_UI_HTML, "text/html")
            elif self.path == "/favicon.ico":
                # 浏览器一定会来要图标，不给就在控制台留一条 404 噪音。
                self.send_response(204)
                self.send_header("Content-Length", "0")
                self.end_headers()
            elif self.path == "/api/config":
                self._send(200, json.dumps(_ui_public(cfg), ensure_ascii=False))
            elif self.path == "/api/context":
                # 启动时用 --dir 指定的当前项目，前端自动填进「项目级选择」
                self._send(200, json.dumps({"dir": getattr(args, "dir", "") or ""}, ensure_ascii=False))
            elif self.path.startswith("/api/project"):
                q = urllib.parse.urlparse(self.path)
                d = urllib.parse.parse_qs(q.query)
                directory = (d.get("dir") or [""])[0]
                try:
                    self._send(200, json.dumps(_ui_project_read(directory), ensure_ascii=False))
                except Exception as e:
                    self._send(200, json.dumps({"ok": False, "message": str(e)[:300]}, ensure_ascii=False))
            else:
                self._send(404, "{}")

        def do_POST(self):
            # 🔴 跨站写请求防护：/api/config 能改全局凭据（端点、key 指向哪），
            #    只监听 127.0.0.1 不等于安全。见 web_guard.py。
            if not web_guard.check_write_request(self.headers, allowed_ports):
                self._send(403, json.dumps({"ok": False, "message": "跨站请求已拒绝"},
                                           ensure_ascii=False))
                return
            n = int(self.headers.get("Content-Length") or 0)
            try:
                data = json.loads(self.rfile.read(n) or b"{}")
            except Exception:
                data = {}
            if self.path == "/api/config":
                merged = _ui_merge(cfg, data)
                save_json(GLOBAL_CFG_PATH, merged)
                cfg.clear()
                cfg.update(merged)
                self._send(200, json.dumps({"ok": True}, ensure_ascii=False))
            elif self.path == "/api/project":
                try:
                    self._send(200, json.dumps(_ui_project_write(
                        data.get("dir") or "", (data.get("channel") or "").strip()), ensure_ascii=False))
                except Exception as e:
                    self._send(200, json.dumps({"ok": False, "message": str(e)[:300]}, ensure_ascii=False))
            elif self.path == "/api/test":
                self._send(200, json.dumps(_ui_test(data), ensure_ascii=False))
            elif self.path == "/api/tts":
                try:
                    audio = _ui_tts(data)
                    self._send(200, audio, "audio/mpeg")
                except Exception as e:
                    self._send(500, json.dumps({"ok": False, "message": str(e)[:300]},
                                               ensure_ascii=False))
            else:
                self._send(404, "{}")

    port = int(getattr(args, "port", 0) or 8765)
    httpd = None
    for p in range(port, port + 12):
        try:
            httpd = http.server.ThreadingHTTPServer(("127.0.0.1", p), Handler)
            port = p
            break
        except OSError:
            continue
    if not httpd:
        die("端口都被占用，换一个 --port")
    url = "http://127.0.0.1:%d/" % port
    info("配置界面已启动：%s" % url)
    info("（这个窗口别关，关了页面就没了；要退出按 Ctrl+C）")

    # 打开浏览器：Windows 下 webbrowser 经常静默失败，所以用系统命令兜底
    if not getattr(args, "no_open", False):
        opened = False
        try:
            opened = webbrowser.open(url, new=2)
        except Exception:
            opened = False
        if not opened:
            try:
                if os.name == "nt":
                    os.startfile(url)  # noqa: S606
                else:
                    subprocess.Popen(["xdg-open", url])
                opened = True
            except Exception:
                pass
        if not opened:
            info("浏览器没能自动打开，手动在浏览器里访问：%s" % url)

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        info("配置界面已关闭")


def cmd_music_ui(args):
    """配乐台：本地网页里试听配乐库、逐镜调音量、一键重新合成。"""
    import http.server
    import urllib.parse
    import webbrowser

    cfg, paths = load_project(args.dir)
    exe = have_ffmpeg(cfg)
    music_dir = os.path.join(paths["audio"], "music")
    os.makedirs(music_dir, exist_ok=True)
    html_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "music_ui.html")
    state = {"proc": None}
    allowed_ports = {int(getattr(args, "port", 0) or 8788)}

    def tracks():
        names = []
        bgm = os.path.join(paths["audio"], "bgm.mp3")
        if os.path.exists(bgm):
            names.append("bgm.mp3")
        for f in sorted(os.listdir(music_dir)):
            if f.lower().endswith((".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg")):
                names.append(f)
        out = []
        for n in names:
            p = os.path.join(paths["audio"], n)
            if not os.path.exists(p):
                p = os.path.join(music_dir, n)
            try:
                d = ff_duration(p, exe) if exe else 0.0
            except Exception:
                d = 0.0
            out.append({"name": n, "dur": round(d, 1)})
        return out

    def timeline():
        shots = load_json(paths["shots"])["shots"]
        entries = []
        t = 0.0
        for s in shots:
            p = os.path.join(paths["clips"], s["id"] + ".mp4")
            d = ff_duration(p, exe) if os.path.exists(p) and exe else float(s.get("duration") or 0)
            entries.append({"id": s["id"], "start": t, "dur": d,
                            "line": (s.get("line") or "").strip(),
                            "scene": (s.get("scene") or {}).get("place") or "",
                            "bgm": s.get("bgm") if s.get("bgm") is not None
                            else (entries[-1]["bgm"] if entries else 0.3)})
            t += d
        return {"title": cfg.get("title") or os.path.basename(paths["root"]),
                "total": t, "shots": entries,
                "tracks": tracks(),
                "current": (load_json(os.path.join(paths["root"], "project.json")) or {}).get("bgm_file") or "bgm.mp3"}

    def save_shot(sid, v):
        p = paths["shots"]
        d = load_json(p)
        for s in d["shots"]:
            if s["id"] == sid:
                s["bgm"] = round(float(v), 3)
        save_json(p, d)

    def set_track(name):
        pp = os.path.join(paths["root"], "project.json")
        conf = load_json(pp) or {}
        conf["bgm_file"] = None if name == "bgm.mp3" else name
        save_json(pp, conf)

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype="application/json"):
            data = body.encode("utf-8") if isinstance(body, str) else body
            self.send_response(code)
            self.send_header("Content-Type", ctype + "; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _file(self, p, ctype):
            if not p or not os.path.exists(p):
                self._send(404, "{}")
                return
            size = os.path.getsize(p)
            rng = self.headers.get("Range")
            start, end = 0, size - 1
            code = 200
            if rng and rng.startswith("bytes="):
                part = rng[6:].split("-")
                start = int(part[0] or 0)
                if len(part) > 1 and part[1]:
                    end = min(int(part[1]), size - 1)
                code = 206
            with open(p, "rb") as f:
                f.seek(start)
                data = f.read(end - start + 1)
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Accept-Ranges", "bytes")
            if code == 206:
                self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            path = urllib.parse.unquote(self.path.split("?")[0])
            if path in ("/", "/index.html"):
                with open(html_path, encoding="utf-8") as f:
                    self._send(200, f.read(), "text/html")
            elif path == "/api/state":
                self._send(200, json.dumps(timeline(), ensure_ascii=False))
            elif path == "/api/status":
                alive = state["proc"] is not None and state["proc"].poll() is None
                fp = os.path.join(paths["out"], "final.mp4")
                self._send(200, json.dumps({
                    "building": alive,
                    "final": os.path.getmtime(fp) if os.path.exists(fp) else 0,
                }, ensure_ascii=False))
            elif path.startswith("/media/track/"):
                name = os.path.basename(path[len("/media/track/"):])
                p = os.path.join(music_dir, name)
                if not os.path.exists(p):
                    p = os.path.join(paths["audio"], name)
                self._file(p, "audio/mpeg")
            elif path.startswith("/media/clip/"):
                name = os.path.basename(path[len("/media/clip/"):])
                self._file(os.path.join(paths["clips"], name), "video/mp4")
            else:
                self._send(404, "{}")

        def do_POST(self):
            # 🔴 跨站写请求防护：/api/upload 能往磁盘写文件，
            #    只监听 127.0.0.1 不等于安全。见 web_guard.py。
            if not web_guard.check_write_request(self.headers, allowed_ports):
                self._send(403, json.dumps({"ok": False, "message": "跨站请求已拒绝"},
                                           ensure_ascii=False))
                return
            n = int(self.headers.get("Content-Length") or 0)
            path = self.path.split("?")[0]
            if path == "/api/upload":
                name = urllib.parse.unquote(self.headers.get("X-Filename") or "track.mp3")
                name = os.path.basename(name)
                body = self.rfile.read(n)
                with open(os.path.join(music_dir, name), "wb") as f:
                    f.write(body)
                self._send(200, json.dumps({"ok": True}, ensure_ascii=False))
                return
            try:
                data = json.loads(self.rfile.read(n) or b"{}")
            except Exception:
                data = {}
            if path == "/api/shot":
                save_shot(data.get("id"), data.get("bgm", 0))
                self._send(200, json.dumps({"ok": True}, ensure_ascii=False))
            elif path == "/api/track":
                set_track(data.get("file") or "bgm.mp3")
                self._send(200, json.dumps({"ok": True}, ensure_ascii=False))
            elif path == "/api/apply":
                if state["proc"] is not None and state["proc"].poll() is None:
                    self._send(200, json.dumps(
                        {"message": "上一次还在合成，等它跑完"}, ensure_ascii=False))
                    return
                # 合成参数跟着项目走：project.json 的 assemble 段可覆盖。
                # 默认不混 TTS（模型片段通常自带人声，混了会双重人声），
                # 但 tighten 默认开——项目若靠留白（开口偏晚是设计），必须显式写 false。
                conf = load_json(os.path.join(paths["root"], "project.json")) or {}
                a = conf.get("assemble") or {}
                cmdline = [sys.executable, os.path.abspath(__file__), "assemble", paths["root"]]
                if a.get("subs"):
                    cmdline.append("--subs")
                if a.get("voice"):
                    cmdline.append("--voice")
                if a.get("tighten") is False:
                    cmdline.append("--no-tighten")
                if a.get("transition"):
                    cmdline += ["--transition", str(a["transition"])]
                state["proc"] = subprocess.Popen(cmdline, cwd=os.path.dirname(
                    os.path.abspath(__file__)), stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL)
                self._send(200, json.dumps(
                    {"message": "已保存，正在后台重新合成（约 1-2 分钟）"},
                    ensure_ascii=False))
            else:
                self._send(404, "{}")

    port = int(getattr(args, "port", 0) or 8788)
    httpd = None
    for p in range(port, port + 12):
        try:
            httpd = http.server.ThreadingHTTPServer(("127.0.0.1", p), Handler)
            port = p
            break
        except OSError:
            continue
    if not httpd:
        die("端口都被占用，换一个 --port")
    url = "http://127.0.0.1:%d/" % port
    info("配乐台已启动：%s（Ctrl+C 退出）" % url)
    try:
        webbrowser.open(url)
    except Exception:
        pass
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        info("配乐台已关闭")


# ----------------------------------------------------------------------------- flow / studio / analyze

def _flow_imports():
    import importlib
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)
    flow = importlib.import_module("flow")
    analysis = importlib.import_module("analysis")
    return flow, analysis


def _flow_paths(paths):
    """给 flow 模块用的 paths（补上 report 目录）。"""
    p = dict(paths)
    p["report"] = os.path.join(paths["root"], "report")
    os.makedirs(p["report"], exist_ok=True)
    return p


def _flow_work_order():
    """编剧作业单（和 story 阶段落盘的一致）。"""
    return (
        "\n---\n\n"
        "## 你必须按这个顺序作业（不许跳步）\n\n"
        "### Step 1：先写这六行（写到 script/story_brief.md）\n\n"
        "```\n我想让观众感觉到：\n主角想要：\n他的阻碍：\n最后他变成了：\n"
        "必须出现的画面：（最多 3 个）\n绝对不能出现的：\n```\n\n"
        "### Step 2：三张表（情绪曲线 / 母题 / 出场表）\n\n"
        "### Step 3：逐镜填四个空（作用 / 因为上一镜…所以… / 动作 / 观众该想什么）\n\n"
        "### Step 4：结构硬伤自查\n\n"
        "- 问句和答句是同一个问题吗？\n- 冲突方天降了吗？\n- 人跑了又回来有交代吗？\n"
        "- 每镜删掉测试：删了故事照样成立的是废镜\n\n"
        "### Step 5：才写 script/shots.json，然后跑 ac.py check\n\n"
        "完整方法论见 references/screenwriting_playbook.md。")


def cmd_flow(args):
    """分阶段跑流程。每阶段可单独重跑；需求改了用 --from 接着跑。"""
    flow, analysis = _flow_imports()

    # --list 不需要项目：列阶段清单不该逼用户先建项目（2026-10-25 体验修正）
    if args.list:
        print("")
        print("  可用阶段（按顺序）：")
        for i, (k, label, arts, desc) in enumerate(flow.STAGES, 1):
            print("    %d. %-10s %-14s %s" % (i, k, label, desc))
            print("       %-10s %-14s 产物：%s" % ("", "", "、".join(arts)))
        print("")
        print("  用法：ac.py flow <项目dir>                  # 从当前进度接着跑")
        print("        ac.py flow <项目dir> --from story     # 从编剧阶段开始跑")
        print("        ac.py flow <项目dir> --stage brief    # 只跑需求分析这一个阶段")
        print("        ac.py flow <项目dir> --stage brief --stage shots")
        print("")
        return

    cfg, paths = load_project(args.dir)
    paths = _flow_paths(paths)
    root = paths["root"]
    os.makedirs(os.path.join(root, "script"), exist_ok=True)

    def mark(k, status, note):
        flow.mark(paths, k, status, note)

    def do_stage(k):
        label = flow.STAGE_BY_KEY[k][1]
        print("\n" + "-" * 62)
        print("  > %s" % label)
        print("-" * 62)
        t0 = time.time()
        pth = paths          # 闭包里不要重新赋值 paths（UnboundLocalError）

        if k == "init":
            if not os.path.exists(os.path.join(root, "project.json")):
                init_project(root, os.path.basename(root))
                cfg2, p2 = load_project(root)
                pth.update(_flow_paths(p2))
            mark(k, "done", "目录骨架已建")
            print("  [OK] 项目目录就绪")

        elif k == "brief":
            idea = ""
            bp = os.path.join(root, "script", "brief.md")
            if os.path.exists(bp):
                with io.open(bp, encoding="utf-8") as f:
                    idea = f.read()
            n = 22
            sj = os.path.join(root, "script", "shots.json")
            if os.path.exists(sj):
                st = load_json(sj, {})
                n = len(st.get("shots") or [])
            flow.brief_template(cfg, pth, idea or "（在工单里写下你的创意）", n, 8)
            mark(k, "done", "工单已生成，等确认")
            print("  [OK] 需求分析工单 -> script/brief.md")
            print("      改完任意一行，然后跑 --from story")
            print("      或者开控制台：ac.py studio %s" % root)

        elif k == "story":
            bp = os.path.join(root, "script", "brief.md")
            if not os.path.exists(bp):
                warn("还没有需求分析工单，先跑 brief 阶段")
                return False
            prompt = (STORY_SYSTEM + "\n\n---\n\n创意：见 script/brief.md 的「一句话创意」段\n"
                      "镜头数：按 brief.md 的目标\n%s\n" % _flow_work_order())
            pp = os.path.join(root, "script", "story_prompt.md")
            with io.open(pp, "w", encoding="utf-8") as f:
                f.write(prompt)
            mark(k, "done", "作业单已落盘，等当前会话模型写故事")
            print("  [OK] 编剧作业单 -> script/story_prompt.md")
            print("      当前会话模型按它写 script/story.md，写完再跑 --from shots")

        elif k == "shots":
            sj = os.path.join(root, "script", "shots.json")
            if not os.path.exists(sj):
                warn("还没有分镜表（script/shots.json）")
                return False
            mark(k, "done", "分镜表就绪")
            p, _jp = analysis.write_report(pth, analysis.analyze(pth))
            print("  [OK] 分镜表就绪")
            print("  [OK] 剧本分析报告 -> %s" % os.path.relpath(p, root))
            print("      里面有 logline四要素/情绪曲线/母题/因果链/问答闭环/结尾高潮")

        elif k == "check":
            p = subprocess.run([sys.executable, os.path.abspath(__file__), "check", root],
                               capture_output=True, text=True, encoding="utf-8",
                               errors="ignore", timeout=600)
            txt = (p.stdout or "") + (p.stderr or "")
            cp = os.path.join(paths["report"], "check.md")
            with io.open(cp, "w", encoding="utf-8") as f:
                f.write(txt)
            print(txt)
            if p.returncode != 0:
                mark(k, "failed", "有必须改的问题")
                return False
            mark(k, "done", "自检通过")
            print("  [OK] 逻辑自检通过（报告 -> report/check.md）")

        elif k == "cast":
            st = load_json(paths["shots"], {})
            chars = st.get("characters") or []
            for c in chars:
                cdir = char_dir(paths, c["name"])
                if os.path.exists(os.path.join(cdir, "face_ref.jpg")):
                    info("%s 已有形象，跳过" % c["name"])
                    continue
                print("  -> 生成角色形象：%s" % c["name"])
                do_char_gen(cfg, paths, c["name"],
                            c.get("desc_en") or c.get("desc") or c["name"],
                            with_turnaround=True)
            mark(k, "done", "%d 个角色形象已生成" % len(chars))
            print("  [OK] 角色定妆完成 -> assets/characters/")

        elif k == "props":
            st = load_json(paths["shots"], {})
            for pr in st.get("props") or []:
                pp = os.path.join(paths["props"], pr["name"] + ".jpg")
                if os.path.exists(pp):
                    continue
                print("  -> 生成道具图：%s" % pr["name"])
                do_prop_gen(cfg, paths, pr["name"],
                            pr.get("desc_en") or pr.get("desc") or pr["name"])
            mark(k, "done", "道具图完成")
            print("  [OK] 道具参考图 -> assets/props/")

        elif k == "frame":
            do_frames(cfg, paths, None, False, dry=False)
            n = len([f for f in os.listdir(paths["frames"]) if f.endswith(".jpg")]) \
                if os.path.isdir(paths["frames"]) else 0
            mark(k, "done", "%d 张首帧" % n)
            print("  [OK] 首帧 %d 张 -> frames/" % n)

        elif k == "video":
            do_videos(cfg, paths, None, False, wait=True)
            n = len([f for f in os.listdir(paths["clips"]) if f.endswith(".mp4")]) \
                if os.path.isdir(paths["clips"]) else 0
            mark(k, "done" if n else "failed", "%d 个片段" % n)
            print("  [OK] 视频 %d 段 -> clips/" % n)

        elif k == "assemble":
            do_assemble(cfg, paths, use_subs=True, native_voice=True,
                        out_name="final-native.mp4")
            mark(k, "done", "成片已出")
            print("  [OK] 成片 -> out/")

        print("  %.1fs" % (time.time() - t0))
        return True

    if args.stage:
        ok = do_stage(args.stage)
        flow.print_flow(paths)
        if not ok:
            sys.exit(1)
        return

    start = args.from_ or "init"
    end = args.to_ or "check"
    if start not in flow.STAGE_KEYS or end not in flow.STAGE_KEYS:
        die("阶段名不对，用 --list 看有哪些")
    si, ei = flow.STAGE_KEYS.index(start), flow.STAGE_KEYS.index(end)
    if ei < si:
        die("--to 必须在 --from 之后")

    for k in flow.STAGE_KEYS[si:ei + 1]:
        if not do_stage(k):
            break
    flow.print_flow(paths)


def cmd_analyze(args):
    """出剧本分析报告。"""
    _flow, analysis = _flow_imports()
    cfg, paths = load_project(args.dir)
    paths = _flow_paths(paths)
    if not os.path.exists(paths["shots"]):
        die("还没有分镜表（script/shots.json）")
    data = analysis.analyze(paths)
    p, jp = analysis.write_report(paths, data)
    print("")
    print("  剧本分析报告")
    print("  -----------------------------------------")
    print("  %d 镜 / 计划 %d 秒" % (data["n_shots"], data["total_seconds"]))
    print("  最低点 %s（%+d）　最高点 %s（%+d）"
          % ((data["low"] or {}).get("id", "-"), (data["low"] or {}).get("v", 0),
             (data["high"] or {}).get("id", "-"), (data["high"] or {}).get("v", 0)))
    if data.get("flat_runs"):
        print("  [!] 平直段：%s"
              % "、".join("%s~%s" % (a, b) for a, b in data["flat_runs"]))
    print("")
    print("  -> %s" % os.path.relpath(p, paths["root"]))
    print("  -> %s" % os.path.relpath(jp, paths["root"]))
    print("")


def cmd_studio(args):
    """打开流程控制台。"""
    import importlib
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)
    studio = importlib.import_module("studio")
    base = os.path.abspath(args.dir)
    if not os.path.isdir(base):
        die("目录不存在：%s" % base)
    studio.serve(base, port=args.port)


# ----------------------------------------------------------------------------- 世界观工作台

def cmd_worldview(args):
    """世界观工作台：网页里查看/修改剧本、分镜、角色、道具、场景、世界观。

    多集会在左侧列出，点一下就切过去。
    """
    import sys as _sys
    _here = os.path.dirname(os.path.abspath(__file__))
    if _here not in _sys.path:
        _sys.path.insert(0, _here)
    import wv_server

    cfg, paths = load_project(args.dir)
    root = paths["root"]
    port = getattr(args, "port", 8777) or 8777
    # 端口被占就顺延
    for p in range(port, port + 20):
        try:
            import socket
            s = socket.socket()
            s.bind(("127.0.0.1", p))
            s.close()
            port = p
            break
        except OSError:
            continue
    wv_server.serve(root, port=port, open_browser=not getattr(args, "no_open", False))


# ----------------------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(prog="ac.py", description="Agnes Clip Pipeline")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("init", help="创建项目文件夹结构")
    p.add_argument("dir")
    p.add_argument("--title", default=None)
    p.add_argument("--force", action="store_true")
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("story", help="写剧本 + 镜头表")
    p.add_argument("dir")
    p.add_argument("--idea", required=True)
    p.add_argument("--shots", type=int, default=10)
    p.add_argument("--seconds", type=float, default=8)
    p.add_argument("--title", default=None)
    p.set_defaults(func=cmd_story)

    p = sub.add_parser("char-gen", help="文本描述生成角色形象（正脸 + 多格角色设定卡）")
    p.add_argument("dir")
    p.add_argument("--name", default="hero")
    p.add_argument("--desc", default=None)
    p.add_argument("--outfit", default=None, help="英文服装；不填则用 shots.json 里的 outfit_en")
    p.add_argument("--tri", action="store_true")
    p.add_argument("--no-card", action="store_true", help="只出正脸，不生成多格设定卡")
    p.add_argument("--card-style", default="sheets", help="设定卡版式：sheets / turnaround")
    p.add_argument("--channel", default="", help="出图通道：agnes / gpt-image / banana；默认跟随配置")
    p.add_argument("--force", action="store_true", help="已存在也重新生成（会重新出图，消耗额度）")
    p.set_defaults(func=cmd_char_gen)

    p = sub.add_parser("char-add", help="导入已有照片作为角色")
    p.add_argument("dir")
    p.add_argument("image")
    p.add_argument("--name", default="hero")
    p.set_defaults(func=cmd_char_add)

    p = sub.add_parser("cast", help="共享角色库：本集/多集复用同一张脸（list / init / push）")
    p.add_argument("dir")
    p.add_argument("action", nargs="?", default="list", choices=["list", "init", "push"])
    p.add_argument("--name", default="")
    p.add_argument("--force", action="store_true")
    p.set_defaults(func=cmd_cast)

    p = sub.add_parser("episode-new", help="在同一系列下新建一集，自动复用已有角色形象")
    p.add_argument("dir", help="已有剧集目录（或系列根目录）")
    p.add_argument("--name", required=True, help="新剧集目录名，如 ep02")
    p.add_argument("--title", default="")
    p.add_argument("--inside", action="store_true",
                   help="新集建在当前项目目录内部（第 1 集就是项目根时用这个）")
    p.set_defaults(func=cmd_episode_new)

    p = sub.add_parser("prop-gen", help="生成道具参考图")
    p.add_argument("dir")
    p.add_argument("--name", required=True)
    p.add_argument("--desc", default=None)
    p.add_argument("--force", action="store_true", help="已存在也重新生成（会重新出图，消耗额度）")
    p.set_defaults(func=cmd_prop_gen)

    p = sub.add_parser("scene-gen", help="按场景四要素生成空场景图（不带人物）")
    p.add_argument("dir")
    p.add_argument("--force", action="store_true")
    p.set_defaults(func=cmd_scene_gen)

    p = sub.add_parser("scene-crop",
                       help="把场景板裁成只含墙面/灯笼的上半幅（去掉凳子、桌沿、门口街景）")
    p.add_argument("dir")
    p.add_argument("--out", default=None, help="输出目录，默认写回 assets/scenes")
    p.add_argument("--keep", type=float, default=0.46,
                   help="保留原图上方比例，默认 0.46（再高会留下桌沿和凳子）")
    p.add_argument("--side", type=float, default=0.08, help="左右各裁掉的比例，默认 0.08")
    p.add_argument("--force", action="store_true")
    p.set_defaults(func=cmd_scene_crop)

    p = sub.add_parser("frame", help="逐镜生成首帧图（--dry-run 只打印最终提示词与参考图）")
    p.add_argument("dir")
    p.add_argument("--only", default=None)
    p.add_argument("--force", action="store_true")
    preview = p.add_mutually_exclusive_group()
    preview.add_argument("--dry-run", action="store_true", help="预览首帧，无生图或素材写入")
    preview.add_argument("--plan", metavar="JSON", help="导出首帧提示词和有序参考图到 JSON，供 Codex 生图")
    p.add_argument("--tail-reference", metavar="IMAGE", help="在单镜 prev-ref 计划末尾附加上一镜尾帧")
    p.set_defaults(func=cmd_frame)

    p = sub.add_parser("frame-import", help="把生成的图片导入为指定镜头的 JPEG 首帧")
    p.add_argument("dir")
    p.add_argument("shot")
    p.add_argument("image")
    p.add_argument("--force", action="store_true")
    p.set_defaults(func=cmd_frame_import)

    p = sub.add_parser("video", help="提交 Agnes 视频任务")
    p.add_argument("dir")
    p.add_argument("--only", default=None)
    p.add_argument("--wait", action="store_true")
    p.add_argument("--force", action="store_true")
    p.add_argument("--allow-paid", action="store_true",
                   help="本次任务允许在免费通道排不上时用付费档（默认要人工确认）")
    p.add_argument("--prepared-frames", action="store_true",
                   help="prev-ref 镜头使用已经准备好的首帧，不在提交前重新调用生图接口")
    p.set_defaults(func=cmd_video)

    p = sub.add_parser("fetch", help="续查已提交任务并下载（读 clips/_pending.json）")
    p.add_argument("dir")
    p.set_defaults(func=cmd_fetch)

    p = sub.add_parser("seam", help="量相邻镜头的接缝跳变（上一镜末帧 vs 下一镜首帧）")
    p.add_argument("dir")
    p.add_argument("--window", type=float, default=0.4, help="取上一镜最后多少秒的帧")
    p.set_defaults(func=cmd_seam)

    p = sub.add_parser("chain", help="自动配对首尾帧接力（默认 auto / --mode prev-ref 多图接力），消灭分镜跳跃")
    p.add_argument("dir")
    p.add_argument("--apply", action="store_true", help="写回 shots.json（不加只预览）")
    p.add_argument("--mode", default="auto", choices=["auto", "prev-ref"],
                   help="auto = 旧规则（无脸特写 link=prev / 可选人物镜 tail_frame）；"
                        "prev-ref = 同场景连续镜改用「尾帧+角色脸+场景板」重新出首帧")
    p.add_argument("--link-run", type=int, default=2,
                   help="prev-ref 模式：同场景内最多连传几段（默认 2，即三镜一组后断开一次）")
    p.add_argument("--tail-run", type=int, default=3, help="同场景内最多连续桥接几镜（默认 3，超过就松一镜让画面呼吸）")
    p.add_argument("--allow-faces", action="store_true",
                   help="🔴 应急口子：允许给有人物的镜头配首尾帧。"
                        "默认关闭（v2.0.0 铁律：首尾帧只给无人物镜用）。"
                        "开了会让人物在两个首帧之间插值漂移，用前先用 seam 量过。")
    p.set_defaults(func=cmd_chain)

    p = sub.add_parser("retime", help="按台词字数重算每镜时长（治「每镜先静 5 秒才开口」的冗长）")
    p.add_argument("dir")
    p.add_argument("--apply", action="store_true", help="写回 shots.json（不加只预览）")
    p.add_argument("--cps", type=float, default=None, help="口播字/秒（默认 %.1f；科普慢速可设 3.0）" % NARRATION_CPS)
    p.add_argument("--pad", type=float, default=1.2, help="开口前留的起势秒数（默认 1.2）")
    p.add_argument("--tail", type=float, default=0.6, help="说完后的收尾秒数（默认 0.6）")
    p.add_argument("--rhythm", default=None,
                   help="无台词镜的剪辑节奏：" + " / ".join(RHYTHM_PRESETS.keys()))
    p.set_defaults(func=cmd_retime)

    p = sub.add_parser("assemble-image", help="image_text 档：静图+推拉+配音+字幕（不跑视频模型，成本几十分之一）")
    p.add_argument("dir")
    p.add_argument("--out", default="final-image.mp4")
    p.add_argument("--force", action="store_true", help="重生成配音")
    p.set_defaults(func=cmd_assemble_image)

    p = sub.add_parser("recall", help="把旧剧集片段剪成回忆（不调 Agnes，不花额度）")
    p.add_argument("dir")
    p.add_argument("--only", default=None)
    p.add_argument("--force", action="store_true")
    p.add_argument("--dry-run", action="store_true", help="只打印每条回忆的入点/时长，不剪")
    p.set_defaults(func=cmd_recall)

    p = sub.add_parser("music", help="生成配乐（comfyui 本地 / volc 火山引擎）")
    p.add_argument("dir")
    p.add_argument("--duration", type=float, default=None)
    p.add_argument("--caption", default=None)
    p.add_argument("--seed", type=int, default=None)
    p.add_argument("--lyrics", default=None,
                   help="歌词（带唱词时用）；不给就是纯器乐 [Instrumental]")
    p.add_argument("--force", action="store_true", help="已存在也重新生成")
    p.add_argument("--provider", default=None,
                   help="comfyui（本地显卡）或 volc（火山引擎豆包音乐，无卡也能跑）")
    p.set_defaults(func=cmd_music)

    p = sub.add_parser("voice", help="按台词生成配音（edge-tts，按角色分配音色）")
    p.add_argument("dir")
    p.add_argument("--force", action="store_true")
    p.add_argument("--no-fit", action="store_true",
                   help="不做「超镜长自动提语速」，按配置语速原样出")
    p.set_defaults(func=cmd_voice)

    p = sub.add_parser("assemble", help="拼接 + 混音出成片（字幕默认关闭）")
    p.add_argument("dir")
    p.add_argument("--subs", action="store_true",
                   help="在合成阶段烧字幕，并用 VAD 对准真实人声位置（默认不加字幕）")
    p.add_argument("--no-tighten", action="store_true",
                   help="不按人声收紧片段（默认会砍掉开口前的静音）")
    p.add_argument("--transition", default=None,
                   help="转场：none / dissolve:0.7 / fadewhite:0.4（穿越、闪回用白闪）")
    p.add_argument("--voice", action="store_true",
                   help="生成并混入 TTS 配音（默认关闭；模型自己会出声时别开，会双重人声）")
    p.add_argument("--native-voice", action="store_true",
                   help="原声模式：不用 TTS，保留模型自己念的台词（配乐自动让位，字幕按原声人声对齐）")
    p.add_argument("--out", default=None,
                   help="成片文件名（默认 final.mp4），例：--out final-native.mp4")
    p.add_argument("--crop-bottom", type=int, default=0,
                   help="裁掉底部多少像素（去掉视频模型自己烧进画面的字幕/水印）")
    p.set_defaults(func=cmd_assemble)

    p = sub.add_parser("sfx", help="按镜头表 sfx 字段生成音效，或把音效叠到已有成片上")
    p.add_argument("dir")
    p.add_argument("--into", default=None,
                   help="把音效叠到这个成片上（视频流直接复制），如 out/final.mp4")
    p.add_argument("--out", default=None, help="叠加输出路径，默认 out/final-sfx.mp4")
    p.set_defaults(func=cmd_sfx)

    p = sub.add_parser("auto", help="全自动：剧本 → 角色 → 道具 → 首帧 → 视频 → 成片")
    p.add_argument("dir")
    p.add_argument("--idea", default="")
    p.add_argument("--shots", type=int, default=10)
    p.add_argument("--seconds", type=float, default=8)
    p.add_argument("--title", default=None)
    p.add_argument("--music", action="store_true")
    p.add_argument("--music-caption", default=None)
    p.add_argument("--subs", action="store_true", help="成片时烧字幕（按真实人声对齐）")
    p.add_argument("--only-first", action="store_true")
    p.add_argument("--regen-story", action="store_true")
    p.add_argument("--force", action="store_true")
    p.set_defaults(func=cmd_auto)

    p = sub.add_parser("audit", help="出成片审计报告（逐镜核对 + 质检 + 成本）")
    p.add_argument("dir")
    p.set_defaults(func=cmd_audit)

    p = sub.add_parser("check", help="剧本逻辑自检（因果链 / 情绪曲线 / 转折铺垫 / 结尾高潮）")
    p.add_argument("dir")
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("status", help="查看进度")
    p.add_argument("dir")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("config-ui", help="打开本地配置界面（推理 / 生图 / 生视频）")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--no-open", action="store_true", help="不自动打开浏览器")
    p.add_argument("--dir", default="", help="当前项目目录，页面自动填入「项目级选择」")
    p.set_defaults(func=cmd_config_ui)

    p = sub.add_parser("views", help="从已有设定卡重切角度参考图（views/front|side|back）")
    p.add_argument("dir")
    p.add_argument("--name", default="", help="只处理某个角色；不给则处理全部")
    p.set_defaults(func=cmd_views)

    p = sub.add_parser("pick-image", help="给单个项目指定出图通道（不写全局配置）")
    p.add_argument("dir")
    p.add_argument("--channel", default="", help="agnes / gpt-image / openai / banana，留空=跟随全局")
    p.set_defaults(func=cmd_pick_image)

    p = sub.add_parser("music-ui", help="打开配乐台（试听配乐库 / 逐镜调音量 / 重新合成）")
    p.add_argument("dir")
    p.add_argument("--port", type=int, default=8788)
    p.set_defaults(func=cmd_music_ui)

    p = sub.add_parser("worldview", help="打开世界观工作台（剧本/分镜/角色/道具/场景/世界观，多集切换）")
    p.add_argument("dir")
    p.add_argument("--port", type=int, default=8777)
    p.add_argument("--no-open", action="store_true", help="不自动开浏览器")
    p.set_defaults(func=cmd_worldview)

    # ── 流程化：分阶段执行 + 流程控制台 ──
    p = sub.add_parser("flow", help="分阶段跑流程（需求分析→编剧→分镜→角色→首帧→视频→成片），"
                                     "每阶段可单独重跑，需求改了从 --from 接着跑")
    p.add_argument("dir", nargs="?", default=None, help="项目目录（--list 时可省略）")
    p.add_argument("--stage", default=None,
                   help="只跑这一个阶段：init/brief/story/shots/check/cast/props/frame/video/assemble")
    p.add_argument("--from", dest="from_", default=None,
                   help="从这一阶段开始跑（前面的阶段必须已完成）")
    p.add_argument("--to", dest="to_", default="check",
                   help="跑到哪一阶段就停（默认 check，视频和成片要单独跑）")
    p.add_argument("--list", action="store_true", help="列出所有阶段")
    p.set_defaults(func=cmd_flow)

    p = sub.add_parser("studio", help="打开流程控制台（本地网页：阶段进度/需求工单/情绪分析/真实角色图与首帧图）")
    p.add_argument("dir", help="项目所在目录（会列出其中所有集）")
    p.add_argument("--port", type=int, default=8770)
    p.add_argument("--no-open", action="store_true", help="不自动开浏览器")
    p.set_defaults(func=cmd_studio)

    p = sub.add_parser("analyze", help="出剧本分析报告（logline四要素/情绪曲线/母题/因果链/问答闭环）")
    p.add_argument("dir")
    p.set_defaults(func=cmd_analyze)

    p = sub.add_parser("setup", help="配置 Agnes 凭据（写入 ~/.workbuddy/agnes-clip.json）")
    p.add_argument("--agnes-endpoint", default=None)
    p.add_argument("--agnes-key", default=None)
    p.add_argument("--agnes-video-model", default=None)
    p.add_argument("--agnes-image-model", default=None)
    p.add_argument("--agnes-text-model", default=None)
    p.add_argument("--agnes-video-endpoint", default=None)
    p.add_argument("--agnes-video-key", default=None)
    p.add_argument("--music-endpoint", default=None)
    p.add_argument("--music-auth", default=None)
    p.add_argument("--music-provider", default=None, help="comfyui 或 volc")
    p.add_argument("--volc-ak", default=None, help="火山引擎 AccessKey")
    p.add_argument("--volc-sk", default=None, help="火山引擎 SecretKey")
    p.add_argument("--check", action="store_true")
    p.set_defaults(func=cmd_setup)

    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
