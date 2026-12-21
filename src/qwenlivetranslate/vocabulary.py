"""生词本：从同传句流自动采集生词，SQLite 存储，Anki 导出。

数据模型（vocabulary 表）：
- word        生词（原文语言的单词条目，小写归一）
- translation 释义（句级译文太粗，这里存句译文供 Anki 例句上下文）
- context     出处句（原文整句——Anki 的 Example 字段）
- source      来源（mic/loopback + 引擎 id，溯源用）
- first_ts / hits  首次遇到时间 / 出现次数（同词重复出现只计次不重插）

采集策略（P2a，词级切分）：
- 句终回调（on_source final）时对原文分词
- 只收"生词候选"：长度 ≥3 的字母词（英文场景）且不在停用词表
- 已在库中的词只 +1 hits（高频词自动浮现，按 hits 排序复习优先级）
"""

from __future__ import annotations

import re
import sqlite3
import sys
import threading
import time
from pathlib import Path

from . import settings as st

# 英语高频功能词（生词本不该收 the/and/is…）
_STOPWORDS = frozenset("""
the a an and or but if then else of to in on at for with by from as is are was
were be been being do does did have has had will would can could should may
might must shall this that these those it its he she they we you i me my his
her their our your them us him so not no yes what which who whom when where
why how all any some more most other such only own same too very just also
than there here about into over after before under above out up down off again
once each few both between during without within along across behind beyond
plus ok okay yeah hey well like really actually basically maybe right going
get got go goes come came make made take taken know knew think thought want
wanted see saw look looked say said tell told ask asked
""".split())

# 字母词匹配（Unicode 感知，G-审计 M8）：旧版 [A-Za-z]{3,} 会把德语
# Mädchen 截成 "dchen"、法语 élève 截成 "lève"，中日俄等非拉丁文字则
# 零采集。现在按 Unicode 字母数字块切词，再按文字类型过滤：
# - 拉丁/西里尔/希腊等有大小写的文字：长度 ≥3，casefold 归并
# - 无大小写的表意文字（中日韩）：不采集（无词边界，零散汉字入生词本
#   噪音极大；旧版实际也是零采集，这里显式不做而非靠正则巧合）
# - 纯数字/含数字混排（1st、covid19 等）不收
_WORD_RE = re.compile(r"[^\W\d_]+", re.UNICODE)
# R21-M6：CJK 字符范围（中日韩）——混排句先按 CJK 切段，再从非 CJK 段
# 提取字母词（旧版 [^\W\d_]+ 把「用Python写代码」整段匹配成一个脏词条）
_CJK_RE = re.compile(r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]+")

# 缩写碎词（don't → don + t 的撇号切断产物，直接过滤）。G-低：去重，
# 删掉 1-2 字母死项（候选至少 3 字母，它们永远匹配不到）
_CONTRACTION_FRAGS = frozenset(
    "don doesn didn isn aren wasn won wouldn couldn shouldn hasn "
    "haven hadn".split())


def _normalize_candidate(raw: str) -> str | None:
    """原始词块 → 归一候选（小写）；不成候选返回 None。"""
    if not any(ch.isupper() or ch.islower() for ch in raw):
        return None  # 无大小写文字（中日韩等）：不采集
    w = raw.casefold()
    if len(w) < 3:
        return None
    if not w.isalpha():
        return None  # 混排数字/组合记号（1st、co2…）不收
    return w


def _load_freq_table() -> frozenset:
    """B 方案：内置通用词频表（google-10000-english 公开数据集前 N 词）。

    高频词=大概率已会 → 不收。档位由 settings.vocab_freq_cutoff 控制
    （默认 5000；调低收更多，调高收更少；0=关闭 B 过滤）。
    结果按档位缓存（R16-L2：避免每次重建 5000 词 frozenset）。
    """
    global _FREQ_LIST, _FREQ_CACHE_CUTOFF, _FREQ_CACHE_SET
    cutoff = _freq_cutoff()
    if cutoff <= 0:
        return frozenset()
    with _FREQ_LOCK:
        return _load_freq_table_locked(cutoff)


def _load_freq_table_locked(cutoff: int) -> frozenset:
    global _FREQ_LIST, _FREQ_CACHE_CUTOFF, _FREQ_CACHE_SET
    if _FREQ_LIST is None:
        try:
            if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
                path = Path(sys._MEIPASS) / "freq_words.txt"
            else:
                path = Path(__file__).resolve().parent.parent.parent / "freq_words.txt"
            with open(path, encoding="utf-8") as _fh:   # R19 低-17：with 管理句柄
                _FREQ_LIST = [w.strip() for w in _fh if w.strip()]
        except Exception as e:  # noqa: BLE001
            # R16-M1：词表缺失不再静默——一次性 stderr 警告（不弹窗不打断），
            # B 层退化为仅 A 层过滤时用户至少能在控制台/日志里看到原因。
            import sys as _sys
            print(f"[vocab] WARNING: freq_words.txt load failed ({e!r}); "
                  "noise filter layer-B disabled", file=_sys.stderr)
            _FREQ_LIST = []
    if _FREQ_CACHE_CUTOFF != cutoff or _FREQ_CACHE_SET is None:
        _FREQ_CACHE_SET = frozenset(
            w for w in _FREQ_LIST[:cutoff] if len(w) >= 3)
        _FREQ_CACHE_CUTOFF = cutoff
    return _FREQ_CACHE_SET


_FREQ_LIST: list[str] | None = None
_FREQ_CACHE_CUTOFF: int | None = None
_FREQ_CACHE_SET: frozenset | None = None
# R20-L8：缓存读写加锁（与 VocabStore 线程安全契约一致；当前生产路径
# 多在 Qt 主线程，但 record_sentence 也可能被后台调用）
_FREQ_LOCK = threading.Lock()


_CUTOFF_CACHE = {"key": None, "val": 5000}


def invalidate_freq_cache() -> None:
    """失效频率档位缓存（settings.save 落盘后 / 测试隔离时调用）。"""
    with _FREQ_LOCK:
        _CUTOFF_CACHE["key"] = None


def _freq_cutoff() -> int:
    """读取用户设置的高频档位（默认 5000）。

    G-低：record_sentence 每句都调本函数——旧版每次 st.load() 都要读盘 +
    json 解析整份 settings.json。按设置文件 (路径, mtime_ns) 缓存档位：
    文件未动直接命中内存，用户改了档位/设置落盘后自动失效。
    """
    try:
        from . import settings as st
        p = st.SETTINGS_PATH
        try:
            stt = p.stat()
            # R18-M9：键里带 mtime_ns + size——NTFS 时间戳粒度约 15ms，
            # 同刻两次写入 mtime_ns 可能相同；size 变化则必失效
            # （R19 低-17：注释与实现对齐，不含 st_ino）
            key = (str(p), stt.st_mtime_ns, stt.st_size)
        except OSError:
            key = (str(p), None, None)
        with _FREQ_LOCK:
            if _CUTOFF_CACHE["key"] == key:
                return _CUTOFF_CACHE["val"]
        # R21-H3：st.load()（申请 settings._RW_LOCK）必须在 _FREQ_LOCK 外——
        # 旧版锁内调 load 与 save→invalidate（持 _RW_LOCK 申请 _FREQ_LOCK）
        # 形成 AB-BA 锁序反转死锁
        val = int(st.load().get("vocab_freq_cutoff", 5000))
        with _FREQ_LOCK:
            _CUTOFF_CACHE["key"] = key
            _CUTOFF_CACHE["val"] = val
        return val
    except Exception:  # noqa: BLE001
        return 5000


def db_path() -> Path:
    """生词库路径：与 settings/history 同目录策略。"""
    return st._base_dir() / "vocabulary.db"


class VocabStore:
    """线程安全生词仓库（与 HistoryStore 同款：单连接 + 锁 + WAL）。"""

    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else db_path()
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute(
            """CREATE TABLE IF NOT EXISTS vocabulary(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                word TEXT NOT NULL,
                translation TEXT,
                context TEXT,
                source TEXT,
                first_ts REAL,
                hits INTEGER DEFAULT 1,
                UNIQUE(word))"""
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_vocab_hits ON vocabulary(hits DESC)")
        self._conn.commit()

    # ---------- 采集 ----------
    @staticmethod
    def extract_candidates(sentence: str) -> list[str]:
        """从一句原文提取生词候选。

        三层过滤：≥3 字母词 + 停用词/碎词（A）+ 通用高频词（B，档位可调）。
        """
        # R18-M9：先 NFC 归一——NFD 分解形式（e + 组合重音符）里的组合
        # 记号在 re 里属 \W，会被切碎（élève → e/le/ve）
        import unicodedata
        norm = unicodedata.normalize("NFC", sentence or "")
        # R21-M6：先按 CJK 切段——「这个API很好用，用Python写代码」
        # 拆出 "API" / "Python" 而不是整段汉字混排脏词
        segments = _CJK_RE.split(norm)
        words = []
        for seg in segments:
            for raw in _WORD_RE.findall(seg):
                w = _normalize_candidate(raw)
                if w is not None:
                    words.append(w)
        freq = _load_freq_table()
        seen: set[str] = set()
        out: list[str] = []
        for w in words:
            if w in _STOPWORDS or w in _CONTRACTION_FRAGS or w in freq:
                continue
            if w in seen:
                continue
            seen.add(w)
            out.append(w)
        return out

    def record_sentence(self, sentence: str, translation: str = "",
                        source: str = "") -> list[str]:
        """句终采集：新词入库（返回新入库的词），旧词 hits+1。"""
        newly: list[str] = []
        cands = self.extract_candidates(sentence)
        if not cands:
            return newly  # R18 低-7：无候选不拿锁不 commit
        with self._lock:
            for w in cands:
                cur = self._conn.execute(
                    "SELECT id FROM vocabulary WHERE word=?", (w,)).fetchone()
                if cur:
                    self._conn.execute(
                        "UPDATE vocabulary SET hits=hits+1 WHERE id=?",
                        (cur[0],))
                else:
                    self._conn.execute(
                        "INSERT INTO vocabulary(word,translation,context,source,first_ts)"
                        " VALUES(?,?,?,?,?)",
                        (w, translation, sentence, source, time.time()))
                    newly.append(w)
            self._conn.commit()
        return newly

    # ---------- 查询 ----------
    def recent(self, limit: int = 200, offset: int = 0) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id,word,translation,context,source,first_ts,hits"
                " FROM vocabulary ORDER BY first_ts DESC LIMIT ? OFFSET ?",
                (limit, offset)).fetchall()
        keys = ("id", "word", "translation", "context", "source",
                "first_ts", "hits")
        return [dict(zip(keys, r)) for r in rows]

    def top(self, limit: int = 50) -> list[dict]:
        """高频词（复习优先）。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT id,word,translation,context,source,first_ts,hits"
                " FROM vocabulary ORDER BY hits DESC, first_ts DESC LIMIT ?",
                (limit,)).fetchall()
        keys = ("id", "word", "translation", "context", "source",
                "first_ts", "hits")
        return [dict(zip(keys, r)) for r in rows]

    def search(self, q: str) -> list[dict]:
        """子串搜索（LIKE 通配符按字面处理——R16-L1：ESCAPE 转义）。

        R21-M6：查询词 casefold——SQLite LIKE 只折叠 ASCII 大小写，
        入库词已 casefold，'Élève' 旧版搜不到 'élève'。"""
        q = (q or "").casefold()
        esc = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        with self._lock:
            rows = self._conn.execute(
                "SELECT id,word,translation,context,source,first_ts,hits"
                " FROM vocabulary WHERE word LIKE ? ESCAPE '\\' ORDER BY hits DESC",
                (f"%{esc}%",)).fetchall()
        keys = ("id", "word", "translation", "context", "source",
                "first_ts", "hits")
        return [dict(zip(keys, r)) for r in rows]

    def count(self) -> int:
        with self._lock:
            return self._conn.execute(
                "SELECT COUNT(*) FROM vocabulary").fetchone()[0]

    def delete(self, word_id: int) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM vocabulary WHERE id=?", (word_id,))
            self._conn.commit()

    # ---------- 维护 ----------
    def purge_common(self) -> int:
        """按当前档位清洗库内已积累的高频噪音词（返回移除数）。

        升级过滤规则后对存量数据的一次性回溯清理。"""
        freq = _load_freq_table()
        if not freq and not _STOPWORDS:
            return 0
        with self._lock:
            cur = self._conn.execute(
                "SELECT id, word FROM vocabulary").fetchall()
            # R18 低-7：cutoff=0（关 B 层）时仍清 A 层停用词/碎词——旧版
            # 因 freq 为空直接 return 0，连停用词都不清
            doomed = [r[0] for r in cur
                      if r[1] in _STOPWORDS or r[1] in _CONTRACTION_FRAGS
                      or r[1] in freq]
            for wid in doomed:
                self._conn.execute(
                    "DELETE FROM vocabulary WHERE id=?", (wid,))
            self._conn.commit()
        return len(doomed)

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:  # noqa: BLE001
                pass

    # ---------- 导出 ----------
    def export_anki_tsv(self, out_path: str | Path,
                        limit: int | None = None) -> int:
        """Anki 直接导入的 TSV（制表符分隔，UTF-8 无 BOM）。

        列：word TAB context TAB translation
        Anki「导入文件」选 Basic (and reversed card) 可直接吃。
        """
        with self._lock:
            if limit:
                rows = self._conn.execute(
                    "SELECT word,context,translation FROM vocabulary"
                    " ORDER BY hits DESC LIMIT ?", (limit,)).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT word,context,translation FROM vocabulary"
                    " ORDER BY hits DESC").fetchall()
        out = Path(out_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        with open(out, "w", encoding="utf-8", newline="") as f:
            for w, ctx, tr in rows:
                # TSV 转义：制表符/换行在字段内替换（Anki 导入容错）。
                # G-安全细节：补 \r（Windows 换行 \r\n 的残留会把一条记录
                # 拆成两行，Anki 报"列数不符"整批导入失败）
                # R19 低-17：Anki 字段按 HTML 渲染——转义 & < > 防原文里的
                # 尖括号被当标签吞掉（制表/换行仍替换为空格）
                esc = lambda s: ((s or "").replace("&", "&amp;")
                                 .replace("<", "&lt;").replace(">", "&gt;")
                                 .replace("\t", " ")
                                 .replace("\r", " ").replace("\n", " "))
                f.write(f"{esc(w)}\t{esc(ctx)}\t{esc(tr)}\n")
        return len(rows)


# ---------- 单例（与 history 同款懒加载） ----------
_STORE: VocabStore | None = None
_STORE_LOCK = threading.Lock()


def shutdown():
    """应用退出时关闭连接（console.closeEvent 调用；与 history.shutdown 对称）。"""
    global _STORE
    with _STORE_LOCK:
        if _STORE is not None:
            try:
                _STORE.close()
            except Exception:  # noqa: BLE001
                pass
            _STORE = None


def store() -> "VocabStore | _NullVocab":
    global _STORE
    with _STORE_LOCK:
        if _STORE is None:
            try:
                _STORE = VocabStore()
            except Exception:  # noqa: BLE001 — 只读目录等：生词本静默停用
                _STORE = _NullVocab()
        return _STORE


class _NullVocab:
    """降级空实现（库不可用时保启动）。"""

    def record_sentence(self, *a, **k):  # noqa: ANN002, ANN003
        return []

    def recent(self, limit=200, offset=0):  # noqa: ANN001
        return []

    def top(self, limit=50):  # noqa: ANN001
        return []

    def search(self, q):  # noqa: ANN001
        return []

    def count(self):  # noqa: ANN201
        return 0

    def delete(self, word_id):  # noqa: ANN001
        pass

    def purge_common(self):  # noqa: ANN201
        # G-审计 M11：降级实现此前缺 purge_common——维护入口在只读目录
        # 降级态调它必 AttributeError。空库无词可清，返回 0。
        return 0

    def export_anki_tsv(self, out_path, limit=None):  # noqa: ANN001
        raise RuntimeError("生词库不可用（目录只读？），无法导出")

    def close(self):  # noqa: D102
        pass
