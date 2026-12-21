"""流式字幕写入、前缀 diff 与双约束段落裁剪（自 overlay.py 拆分）。"""

from __future__ import annotations

from PySide6.QtCore import QTimer
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QTextBrowser


def _esc(s: str) -> str:
    # R19 低-18：换行先归一为空格——QTextBrowser 的 HTML 会把 \n 折叠，
    # 前缀 diff 的转义体比较与实际渲染不一致会造成增量错位
    return ((s or "").replace("\r", " ").replace("\n", " ")
            .replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


class OverlayStreamingMixin:
    """原文/译文连续块的流式增量写入、句段复位与视口裁剪。"""

    # ---------- 句子裁剪（整段化：按 sent_starts 起始位记录删整句） ----------

    def _trim_lines(self, browser: QTextBrowser, limit: int):
        """裁剪：按句数上限删最旧句，且保证剩余内容不超过视口显示行数。

        两层约束（用户实测"第二行遮第一行"修复）：
        ① 句数 ≤ display_sentences；
        ② 文档实际高度 ≤ 视口高度 ×1.05（余量）——句子折行时"2 句"
          可能占 8 显示行而视口只装 4 行，滚到底顶部行必然被滚出，
          必须继续裁最旧句直到整体装得下。
        """
        if limit <= 0:
            return
        # R21 低-4：隐藏态（show_original=False 启动）viewport 高为 0，
        # 高度约束会误裁到只剩 1 句——此时仅按句数限制
        vp_h = browser.viewport().height()
        height_constrained = browser.isVisible() and vp_h > 0
        doc = browser.document()
        starts = browser.property("sent_starts")
        starts = starts if isinstance(starts, list) else []
        guard = 0
        while len(starts) > 1 and guard < 100:
            guard += 1
            doc_h = doc.size().height()
            fits = (not height_constrained) or doc_h <= vp_h * 1.05 + 2
            if len(starts) <= limit and fits:
                break
            # 保底：只剩最后一句时不再裁（单句超视口属显示问题，
            # 裁掉=字幕瞬间清空，比滚动更糟；句内滚动可见最新内容）
            # 删最旧一句：从其起点到下一句起点（或文尾）；偏移量用
            # 【钳制后的实际区间】计算（G-审计 M10：原式用未钳制的
            # cut_to - cut_from，越界时与真实删除量不一致，后续
            # sent_starts / state.start 会整体偏移）
            end_pos = doc.characterCount() - 1
            cut_from = min(starts[0], end_pos)
            cut_to = min(starts[1] if len(starts) > 1 else end_pos, end_pos)
            cur = QTextCursor(doc)
            cur.setPosition(cut_from)
            cur.setPosition(cut_to, QTextCursor.KeepAnchor)
            cur.removeSelectedText()
            removed = cut_to - cut_from
            starts = starts[1:]
            # 剩余句起点统一前移 removed（它们都在 cut_to 之后）；
            # 等值边界（前句起点==被删句终点）也必须前移，否则起点重复；
            # max(0,·) 下界钳制：removed 与 Qt 实删数若有偏差（HTML 实体
            # 折算等）防止负起点导致后续裁剪窗口错位（第五轮审计 Bug3）
            starts = [max(0, s - removed) for s in starts]
            # 当前流式段起点同步修正：只有被删的是历史句（start 恒指向
            # 最后一句=保留窗口内，正常不会命中此分支），仅防御异常顺序
            state = self._src_state if browser is self.src_browser else self._trn_state
            if state["start"] is not None:
                if state["start"] > cut_to:
                    state["start"] -= removed
                elif state["start"] > cut_from:
                    # 起点落在被删区间内：复位，但保留已有文本标记，
                    # 下次 delta 走"从当前句尾继续"而非重开新句重复全文
                    state["start"] = max(0, cut_from)
        browser.setProperty("sent_starts", starts)

    # ---------- 流式写入 ----------
    @staticmethod
    def _split_span(html: str):
        """拆 <span ...>BODY</span> → (开标签, 转义体 text)。非此结构返回 None。

        R16-Antigravity H1：前缀 diff 必须比【转义体 text】而非整段 html——
        旧实现拿带 </span> 的完整快照比前缀，`html.startswith(old_html)`
        恒 False，每帧都退回整句重写，所谓"零闪烁 diff"从未生效。"""
        open_end = html.find(">")
        if open_end < 0 or not html.endswith("</span>"):
            return None, None
        return html[:open_end + 1], html[open_end + 1:-7]

    def _stream(self, browser: QTextBrowser, state: dict, html: str, new_para: bool,
                plain_head: str = ""):
        """增量写入：句子连成整段（智能分隔），流式 delta 就地追加。

        防 flicker 关键：delta 到达时只 append 新增尾部（前缀 diff），
        绝不整段 KeepAnchor 重写——整段重排是高频 delta 下闪烁/
        跳动的根源。state["html"] 缓存本句已写入的完整 HTML，
        state["body"] 缓存其转义体（前缀比较对象）。"""
        doc = browser.document()
        cur = QTextCursor(doc)
        if state["start"] is None:
            cur.movePosition(QTextCursor.End)
            if doc.characterCount() > 1 and new_para:
                # 连成整段：句间智能空格（拉丁字母/数字粘连防护）
                tail = doc.characterAt(doc.characterCount() - 2)
                head_c = plain_head[0] if plain_head else ""

                def _word_char(ch: str) -> bool:
                    # R20-L4：认 Unicode 字母/数字（德 ü/法 é/西 ñ 等），
                    # 排除 CJK（中日韩句间不需要空格）
                    if not ch or not ch.isalnum():
                        return False
                    o = ord(ch)
                    return not (0x4E00 <= o <= 0x9FFF or 0x3040 <= o <= 0x30FF
                                or 0xAC00 <= o <= 0xD7AF)
                if head_c and tail and _word_char(tail) and _word_char(head_c):
                    cur.insertText(" ")
            state["start"] = cur.position()
            # 记录本句起始位（裁剪按此删除整句）
            starts = browser.property("sent_starts")
            starts = starts if isinstance(starts, list) else []
            starts.append(state["start"])
            browser.setProperty("sent_starts", starts)
            state["html"] = ""  # 新句从零累积
            state["body"] = ""
        else:
            cur.setPosition(state["start"], QTextCursor.MoveAnchor)
        # 前缀 diff：在转义体上比较（H1），只写入新增的转义尾部。
        # 返回 True=走了增量追加，False=整句替换 fallback（测试断言用）
        incremental = False
        old_body = state.get("body", "")
        open_tag, body = self._split_span(html)
        first_frame = state.get("html", "") == ""
        if (not first_frame and body is not None
                and old_body is not None
                and state.get("html_open") == open_tag
                and body.startswith(old_body)):
            delta = body[len(old_body):]
            state["html"] = html
            state["body"] = body
            incremental = True
            if delta:
                cur.movePosition(QTextCursor.End)
                # Qt 的 insertHtml 会吞掉片段开头的空格（HTML 折叠规则），
                # 所以增量走 insertText 插纯文本：光标在 span 内继承颜色，
                # 前导空格也原样保留
                import html as _html_mod
                cur.insertText(_html_mod.unescape(delta))
        else:
            # 首帧 / 快照不兼容（服务器改写了前缀）：整句写入保正确性
            cur.movePosition(QTextCursor.End, QTextCursor.KeepAnchor)
            cur.insertHtml(html)
            state["html"] = html
            state["body"] = body if body is not None else ""
        state["html_open"] = open_tag
        sb = browser.verticalScrollBar()
        # 滚到底必须在【布局完成后】执行：insertHtml 后立即 setValue(max)
        # 拿到的是旧文档的 max（Qt 排版延迟到事件循环），新句首行会被
        # 滚出视口"遮住"，直到下一条 delta 才跳出来（用户实测报告）。
        # singleShot(0) 把滚动排到本轮事件循环的布局之后。
        # G-审计 M10：定时器绑定 self 生命周期（context 重载）——窗口关闭
        # 销毁后挂起回调会被 Qt 自动取消，不会对已删除的浏览器/滚动条
        # 下手；仍保留 RuntimeError 防御（极端竞态）。
        def _scroll_bottom():
            try:
                sb.setValue(sb.maximum())
            except RuntimeError:  # noqa: PERF203
                pass
        QTimer.singleShot(0, self, _scroll_bottom)
        return incremental

    def begin_utterance(self):
        """新句开始：两块的下一次写入各起新段。"""
        if self._src_state["start"] is not None or self._trn_state["start"] is not None:
            self._src_state = {"start": None, "speaker": None, "html": "", "body": "", "html_open": ""}
            self._trn_state = {"start": None, "html": "", "body": "", "html_open": ""}

    def set_source(self, speaker, text):
        # 注：qwen3.8 实际不下发说话人字段（speaker 恒 None），
        # 说话人标签功能已于 2026-09-20 移除；参数保留兼容调用方签名
        if not text or not text.strip():
            return  # R18 低-8 / R20-L3：空/纯空白首帧不写空 span（颜色继承丢失）
        html = f"<span style='color:#9EC9FF'>{_esc(text)}</span>"
        self._stream(self.src_browser, self._src_state, html, new_para=True,
                     plain_head=text)
        self._trim_lines(self.src_browser, int(self.cfg.get("display_sentences", 4)))

    def set_translation(self, text):
        if not text or not text.strip():
            return  # R18 低-8 / R20-L3：同 set_source
        html = f"<span style='color:#FFFFFF'>{_esc(text)}</span>"
        self._stream(self.trn_browser, self._trn_state, html, new_para=True,
                     plain_head=text)
        self._trim_lines(self.trn_browser, int(self.cfg.get("display_sentences", 4)))

    def finalize_utterance(self):
        # 段内容已就地写入，只需复位段起点（下句起新段）
        self._src_state = {"start": None, "speaker": None, "html": "", "body": "", "html_open": ""}
        self._trn_state = {"start": None, "html": "", "body": "", "html_open": ""}

    def finalize_src_utterance(self):
        """原文句终：只复位原文段状态（译文块独立节奏，互不影响）。"""
        self._src_state = {"start": None, "speaker": None, "html": "", "body": "", "html_open": ""}
