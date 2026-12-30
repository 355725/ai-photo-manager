"""文件与路径工具：长路径、中文路径、图片枚举。

RAW 支持策略（覆盖「所有相机 RAW 格式」）：
1. 扩展名白名单 `RAW_EXTS`：收录 LibRaw 支持的全部主流与长尾厂商格式。
2. 内容兜底 `sniff_raw(path)`：当扩展名不在白名单（或被改名）时，按文件头
   魔数判断是否为 RAW（TIFF 字节序 / 富士 FUJIFILMCCD-RAW / Phase One 等），
   交由 rawpy 尝试解码，做到「能读就读」。
"""
import os
from pathlib import Path
from typing import Sequence

# 普通位图
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}

# 相机 RAW —— 需 rawpy（基于 LibRaw）解码。
# 收录 LibRaw 官方支持的全部厂商原始格式，做到「所有 RAW 格式」全覆盖。
RAW_EXTS = {
    # 尼康 Nikon
    ".nef", ".nrw",
    # 佳能 Canon
    ".crw", ".cr2", ".cr3",
    # 索尼 Sony
    ".arw", ".srf", ".sr2", ".srw",
    # Adobe 数码负片（多机型通用）
    ".dng",
    # 松下 Panasonic / 徕卡 Leica
    ".raw", ".rw2", ".rwl",
    # 富士 Fujifilm
    ".raf",
    # 奥林巴斯 Olympus
    ".orf",
    # 宾得 Pentax
    ".pef",
    # 哈苏 Hasselblad
    ".3fr", ".fff",
    # 飞思 Phase One / Leaf
    ".iiq", ".cap", ".mos",
    # 玛米亚 Mamiya
    ".mef",
    # 美能达 Minolta
    ".mrw",
    # 爱普生 Epson
    ".erf",
    # 柯达 Kodak
    ".kdc", ".dcr", ".dcs", ".drf",
    # 适马 Sigma
    ".x3f",
    # 卡西欧 Casio
    ".bay",
    # Sinar
    ".cs1",
    # RED / ARRI 电影机
    ".r3d", ".ari",
    # 其它长尾（LibRaw 历史支持）
    ".j6i", ".kc2", ".mdc", ".nut", ".pxn", ".qtk", ".stx",
}
ALL_IMAGE_EXTS = IMAGE_EXTS | RAW_EXTS

# 文件头魔数（用于扩展名不在白名单时的内容兜底判断）
# 多数 RAW 基于 TIFF（字节序标记 0x49492A00 "II*\0" 或 0x4D4D002A "MM\0*"），
# 富士 RAF 有独立魔数，Phase One IIQ 也是 TIFF 变体。
_TIFF_LE = b"II*\x00"      # little-endian TIFF
_TIFF_BE = b"MM\x00*"      # big-endian TIFF
_FUJI_MAGIC = b"FUJIFILMCCD-RAW"  # 富士 RAF


def is_photo_file(path: str) -> bool:
    """单个路径是不是本 app 能读的 photo（普通位图 + 相机 RAW）。

    与 `iter_images` 共用同一份白名单 `ALL_IMAGE_EXTS`，**别再各写一套扩展名判断**
    （踩过的坑：拖拽只认 IMAGE_EXTS → 把富士 .raf 悄悄挡掉了）。
    """
    if not path:
        return False
    return Path(path).suffix.lower() in ALL_IMAGE_EXTS


def normalize_path(p: str) -> str:
    """规范化并加 Windows 长路径前缀，规避 260 字符限制与中文路径问题。"""
    p = os.path.abspath(os.path.normpath(p))
    if os.name == "nt" and not p.startswith("\\\\?\\"):
        p = "\\\\?\\" + p
    return p


def sniff_raw(path: str) -> bool:
    """按文件头魔数判断是否「可能」是 RAW（扩展名兜底，零依赖、仅读前 32 字节）。

    用于扩展名被改名 / 不在白名单时的兜底：返回 True 时建议交由 rawpy 尝试解码。
    注意：普通 TIFF 也会命中 TIFF 魔数，因此本函数仅作「值得让 rawpy 试一下」的
    信号，不保证一定能解码。
    """
    try:
        with open(path, "rb") as fh:
            head = fh.read(32)
    except OSError:
        return False
    if not head:
        return False
    if head.startswith(_FUJI_MAGIC):
        return True
    # TIFF 字节序标记（覆盖 CR2/NEF/ARW/DNG/ORF/RW2/IIQ/PEF 等 TIFF 变体）
    if head[:4] == _TIFF_LE or head[:4] == _TIFF_BE:
        return True
    return False


# 位图文件头魔数：扫描时用于挡掉「扩展名对、内容已损坏」的假图
# （如下载中断的 .jpg，头部不是 \xff\xd8\xff，PIL 一解码就崩）。只校验位图，
# RAW 放行（格式签名为空易误伤，交给 rawpy 解码兜底）。
_RASTER_SIGS = (
    b"\xff\xd8\xff",                                    # JPEG
    b"\x89PNG\r\n\x1a\n",                              # PNG
    b"GIF87a", b"GIF89a",                              # GIF
    b"BM",                                             # BMP
    b"RIFF",                                           # WEBP（再验 4 字节后 WEBP）
)


def _raster_sig_ok(path: str) -> bool:
    """位图文件头是否像样的图片（只读前 16 字节，几乎零成本）。

    返回 False 的典型场景：文件扩展名是 .jpg 但内容已损坏/被截断/根本不是图。
    这类文件若放进图库，下游缩略图/EXIF/对比解码会崩或显示空白，故扫描时直接剔除。
    """
    try:
        with open(path, "rb") as fh:
            head = fh.read(16)
    except OSError:
        return False
    if len(head) < 3:
        return False
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return True
    for sig in _RASTER_SIGS:
        if head.startswith(sig):
            return True
    return False


def iter_images(folder: str, exclude_dirs: Sequence[str] = (),
                should_stop=None, on_dir=None):
    """逐个产出受支持的图片路径（生成器版 list_images）。

    与 `list_images` **共用同一份遍历/排除逻辑**（排除规则很容易写错，绝不能有两套
    实现分叉）。额外给调用方两个钩子，用于大目录下的「进度显示 + 可取消」：

    - `should_stop()` 返回 True 时立即结束（用户取消 / 切换目录）；
    - `on_dir(root)` 每进入一个未被排除的目录回调一次。

    exclude_dirs：需要跳过的目录（含其子目录），用于排除「输出目录」——默认输出目录
    位于照片文件夹内部，若不排除，第二次分析会把上次导出的副本当成新照片重新分析
    （结果被污染、耗时翻倍）。

    另外**始终**跳过归档输出目录（见 `looks_like_archive`）：只排除「本次」输出目录
    是不够的，换一个新输出目录后，旧归档仍会被再次摄入——实测已发生过（上一轮产物
    被重扫、判重后写回「去重/<输出目录名>/…」，还白花一次 API 钱）。
    """
    folder = normalize_path(folder)
    excluded = set()
    for d in exclude_dirs or ():
        if not d:
            continue
        try:
            excluded.add(os.path.realpath(normalize_path(d)))
        except Exception:
            continue

    for root, dirs, files in os.walk(folder):
        if should_stop and should_stop():
            return
        # 剪掉归档目录，避免把上一次的归档产物当新照片重新摄入
        dirs[:] = [d for d in dirs if not looks_like_archive(os.path.join(root, d))]
        if excluded:
            real_root = os.path.realpath(root)
            if any(real_root == e or real_root.startswith(e + os.sep) for e in excluded):
                dirs[:] = []
                continue
        if on_dir:
            on_dir(root)
        for f in files:
            ext = Path(f).suffix.lower()
            if ext not in ALL_IMAGE_EXTS:
                continue
            # 位图（jpg/png/webp/bmp/tif/tiff）必须文件头也像样，否则坏图混进图库
            # 会让缩略图/对比解码崩溃；RAW 靠扩展名 + rawpy 兜底，不在此校验
            if ext in IMAGE_EXTS and not _raster_sig_ok(os.path.join(root, f)):
                continue
            yield os.path.join(root, f)


def list_images(folder: str, exclude_dirs: Sequence[str] = ()):
    """递归枚举文件夹下所有受支持图片（含 RAW 白名单）。

    大目录下这会阻塞较久（实测主目录可达十几秒），**UI 里请用
    `iter_images` + 工作线程**，不要直接在主线程调用。
    """
    return list(iter_images(folder, exclude_dirs))


# --------------------------------------------------------------------------- #
# 归档目录识别：防止「自己吃自己」
# --------------------------------------------------------------------------- #
# 背景（实测 bug）：默认输出目录位于**输入目录内部**（= 输入目录/AI摄影管家_<时间戳>），
# 而归档会保留源目录结构。早期实现只排除「本次」输出目录，于是换一个新输出目录后，
# **上一次的归档副本会被当成新照片重新分析**，判重后写回 `去重/<输出目录名>/<原分类>/…`，
# 还白白多花一次 API 费用（实测输出目录里出现了自我嵌套、md5 完全相同的副本）。
# 因此扫描时必须**始终**跳过归档目录。
ARCHIVE_MARKER = ".ai_photo_manager_archive"
ARCHIVE_NAME_PREFIX = "AI显影_"
# 旧版应用名（2026-09-15 更名前），已存在的归档目录仍需识别跳过
_LEGACY_NAME_PREFIXES = ("AI摄影管家_",)


def looks_like_archive(path: str) -> bool:
    """判断目录是否为本应用的归档输出目录（扫描时应跳过）。

    两条判据任一命中即可：
    1. 目录名以 `AI显影_`（或旧版 `AI摄影管家_`）开头 —— 本应用输出目录的命名
       （含 `AI显影_精评`、旧版 `AI摄影管家_精评`）；
    2. 目录内有标记文件 `.ai_photo_manager_archive` —— 归档时写入，**即使用户把输出
       目录改了名也能识别**（新归档会写；老归档靠判据 1 兜底）。
    """
    name = os.path.basename(os.path.normpath(path or ""))
    if name.startswith(ARCHIVE_NAME_PREFIX) or name.startswith(_LEGACY_NAME_PREFIXES):
        return True
    try:
        return os.path.isfile(os.path.join(path, ARCHIVE_MARKER))
    except OSError:
        return False


def mark_archive(output_dir: str) -> bool:
    """在归档输出目录里写标记文件，便于**改名后**仍能被识别。

    失败只返回 False，不抛异常（不该因为写不了标记就让归档中断）。
    """
    if not output_dir:
        return False
    try:
        os.makedirs(output_dir, exist_ok=True)
        with open(os.path.join(output_dir, ARCHIVE_MARKER), "w", encoding="utf-8") as f:
            f.write("本目录是 AI显影（原 AI摄影管家）的归档输出，扫描时会自动跳过。\n")
        return True
    except OSError:
        return False


def safe_filename(name: str) -> str:
    for c in '<>:"/\\|?*':
        name = name.replace(c, "_")
    return name


def unique_stems(names: Sequence[str]) -> list:
    """为一批文件名计算互不冲突的「主干名」(去扩展名)，用于批量落盘避免同名覆盖。

    只对**重复出现**的主干名追加 `_2`/`_3`…；首次出现保持原名（最小惊讶）。

    场景：多目录导入时 `IMG_0001.JPG` 必然重名，若直接以原文件名落盘，
    后一张会静默覆盖前一张（导出计数还会骗人）。
    """
    seen = set()
    out = []
    for n in names:
        stem = os.path.splitext(os.path.basename(n or ""))[0].strip() or "untitled"
        if stem not in seen:
            seen.add(stem)
            out.append(stem)
            continue
        i = 2
        while f"{stem}_{i}" in seen:
            i += 1
        cand = f"{stem}_{i}"
        seen.add(cand)
        out.append(cand)
    return out


def _trash_call(path: str) -> bool:
    """真正执行「移入废纸篓」。单独抽出来便于测试替换（不污染测试机废纸篓）。

    Qt 只在调用时懒导入：本模块属核心层（移动端后端也会用），
    不能在模块顶层引入 PySide6。
    """
    from PySide6.QtCore import QFile
    return bool(QFile.moveToTrash(path))


def trash_file(path: str) -> str:
    """把文件移入**系统废纸篓**（macOS 原生「删除」语义，等同访达 ⌘⌫）。

    返回空字符串表示成功；否则返回失败原因。

    安全约定（务必遵守）：
    - **绝不永久删除**：只移入废纸篓，用户可从废纸篓「放回原处」。
    - 跨卷（外置盘）由系统自动落到该卷的 `.Trashes`，不跨设备搬运。
    - 调用方必须先做**二次确认**，再调本函数。
    """
    if not path:
        return "路径为空"
    if not os.path.exists(path):
        return "文件不存在（可能已被移动）"
    try:
        ok = _trash_call(path)
    except Exception as exc:                     # 权限/只读卷等
        return f"移入废纸篓失败：{exc}"
    if not ok:
        return "移入废纸篓失败（可能无权限或磁盘只读）"
    return ""

