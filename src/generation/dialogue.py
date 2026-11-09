# -*- coding: utf-8 -*-
"""
多轮对话管理模块
=================
管理多轮对话上下文，支持：

1. 对话历史保持：维护最近 N 轮对话
2. 指代消解：通过 LLM 将"它"、"这个药"等指代词替换为具体药品名
3. 上下文窗口控制：防止对话历史超出 token 限制

使用方式：
    dm = DialogueManager(llm_client)
    dm.add_user_message("人参的性味归经是什么？")
    dm.add_assistant_message("人参的性味为甘、微苦...")
    resolved = dm.resolve_query("那它的功能主治呢？")
    # resolved => "那人参的功能主治呢？"
"""
import logging
from concurrent.futures import ThreadPoolExecutor
from typing import List, Dict, Optional
from dataclasses import dataclass, field

from config import (
    DIALOGUE_MAX_HISTORY, DIALOGUE_CONTEXT_WINDOW,
    ENABLE_MEMORY_PERSIST, MEMORY_RESTORE_TURNS,
    ENABLE_MEMORY_SUMMARY, MEMORY_SUMMARY_MIN_TURNS, MEMORY_SUMMARY_INTERVAL,
    ENABLE_MEMORY_FACTS, MEMORY_FACTS_MAX,
    SECTION_MARKERS,
)

logger = logging.getLogger(__name__)

# 摘要生成放到后台线程，避免多一次 LLM 调用（2~5s）拖慢回答。
# 单个会话同一时刻最多一个任务在跑，2 个 worker 足够；失败只记日志。
_SUMMARY_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix='mem-summary')


@dataclass
class DialogueTurn:
    """单轮对话"""
    role: str           # "user" 或 "assistant"
    content: str        # 消息内容
    query: str = ""     # 原始查询（仅 user 角色有）


class DialogueManager:
    """
    多轮对话管理器。

    负责维护对话历史、执行指代消解、控制上下文窗口。

    使用方式：
        dm = DialogueManager(llm_client)
        # 第一轮
        resolved_q = dm.resolve_query("人参的性味归经是什么？")
        dm.add_user_message(resolved_q)
        dm.add_assistant_message(answer)
        # 第二轮
        resolved_q = dm.resolve_query("那它的功能主治呢？")
        # resolved_q => "那人参的功能主治呢？"
    """

    def __init__(
        self,
        llm_client=None,
        max_history: int = None,
        session_id: str = None,
        store=None,
        drug_names: List[str] = None,
        user_id: str = None,
    ):
        """
        Args:
            llm_client: LLM 客户端实例（用于指代消解）。如不提供则跳过指代消解。
            max_history: 保留的最大对话轮数
            session_id: 会话 ID；提供且开启持久化时，会从库里恢复最近几轮
            store: 记忆存储实例（默认取全局单例）
            drug_names: 药典药名清单，用于确定性地跟踪「当前讨论的药」
            user_id: 用户标识（X-User-Id）；长期事实按它聚合、跨会话生效
        """
        self.llm_client = llm_client
        self.max_history = max_history or DIALOGUE_MAX_HISTORY
        self.session_id = session_id
        self.user_id = user_id or 'default'
        self.history: List[DialogueTurn] = []

        # 短期工作状态：这场对话「正在聊什么」，不是聊天记录备份。
        # current_drug     最近明确在问的那一味（「它 / 这个药」）
        # candidate_drugs  最近提到的 2～3 味，按出现顺序（「前者 / 后者 / 它们」）
        # current_section  最近问的药典章节（「那用量呢」）
        # open_questions   本场没答上的问题（检索空 / 药典未收录），避免下一轮空转
        self.current_drug: Optional[str] = None
        self.candidate_drugs: List[str] = []
        self.current_section: Optional[str] = None
        self.open_questions: List[str] = []
        self.drug_names: List[str] = sorted(drug_names, key=len, reverse=True) if drug_names else []
        self._section_aliases = self._build_section_aliases()

        # 三槽摘要：focus / asked_sections / open_questions
        self.summary: Optional[Dict] = None
        self._last_summary_turn = 0
        # 累计轮数：不随 _trim_history 减少，用于摘要节流
        # （若用 turn_count，超过 max_history 后恒为 5，摘要永远不再刷新）
        self._total_turns = 0

        # 记忆持久化：失败即退化为纯内存，绝不影响对话主流程
        self.store = None
        if ENABLE_MEMORY_PERSIST:
            try:
                from memory.store import get_memory_store
                self.store = store or get_memory_store()
            except Exception as e:
                logger.warning(f"记忆存储初始化失败，退化为纯内存: {e}")

        if self.store and self.session_id:
            self.store.touch_session(self.session_id)
            self._restore()
            self.summary = self.store.load_summary(self.session_id)
            self._rebuild_open_questions()
        # 恢复会话时同步累计轮数，避免节流从 0 重来
        self._total_turns = self.turn_count

        # 长期事实（P2）：按 user_id 聚合、跨会话，随用随从库里取
        self._facts: List[Dict] = []
        self._last_facts_turn = 0
        # 记忆任务执行器：默认后台线程，测试可注入同步执行器
        self._mem_executor = _SUMMARY_EXECUTOR
        if ENABLE_MEMORY_FACTS and self.store:
            try:
                self._facts = self.store.load_facts(self.user_id)
            except Exception as e:
                logger.warning(f"加载用户事实失败（不影响对话）: {e}")

    # ----------------------------------------------------------
    # 长期事实（P2：过敏史 / 在服药物 / 特殊人群 / 基础病况，跨会话）
    # ----------------------------------------------------------

    def get_facts_text(self, pending_user_text: str = "") -> str:
        """返回可注入 prompt 的事实文本；没有事实返回空串。

        pending_user_text：本轮用户原话。命中事实信号时先拼进 prompt，
        这样「我对人参过敏，还能喝参茶吗」当轮就能用上，不必等后台抽取。
        """
        from memory.facts import format_facts, has_fact_signal, MAX_FACTS_TEXT_CHARS
        base = format_facts(self._facts)
        pending = (pending_user_text or "").strip()
        if pending and has_fact_signal(pending):
            live = f"- 本轮用户自述（须优先遵守）：{pending[:80]}"
            merged = f"{live}\n{base}" if base else live
            return merged[:MAX_FACTS_TEXT_CHARS]
        return base

    def schedule_facts(self):
        """一轮结束后按信号词触发后台事实抽取（与摘要同一节奏）。

        关键词前置过滤是确定性成本闸门：没提过敏/在服药/特殊人群的轮次
        不值得多花一次 LLM 调用。失败静默，绝不影响回答。
        """
        if not (ENABLE_MEMORY_FACTS and self.llm_client and self.store):
            return
        # 只看最近的用户发言里有没有事实信号
        from memory.facts import has_fact_signal
        user_text = ""
        for turn in reversed(self.history):
            if turn.role == 'user':
                user_text = turn.content
                break
        if not has_fact_signal(user_text):
            return
        if self._total_turns - self._last_facts_turn < 1:
            return
        self._last_facts_turn = self._total_turns
        try:
            self._mem_executor.submit(
                self._refresh_facts, list(self.history), self.user_id
            )
        except Exception as e:
            logger.warning(f"提交事实抽取任务失败（不影响对话）: {e}")

    def _refresh_facts(self, history: List[DialogueTurn], user_id: str):
        """后台线程：抽取事实 → 合并/纠错 → 容量淘汰 → 落库"""
        try:
            from memory.facts import extract_facts, format_facts
            current = self.store.load_facts(user_id) if self.store else []
            result = extract_facts(
                self.llm_client, history, format_facts(current)
            )
            if not result:
                return

            # 1. 显式纠错：被用户否认/推翻的旧事实直接删（保护位也拦不住
            #    显式删除，只是拦自动覆盖与容量淘汰）
            for content in result.get('retract') or []:
                self.store.delete_fact(user_id, content)

            # 2. 合并新事实；remember=true 的置纠错保护位
            for f in result.get('facts') or []:
                self.store.upsert_fact(
                    user_id, f['type'], f['content'],
                    protected=f.get('remember', False),
                )

            # 3. 容量淘汰（保护位事实永不淘汰）
            self.store.evict_facts(user_id, MEMORY_FACTS_MAX)

            self._facts = self.store.load_facts(user_id)
            n_new = len(result.get('facts') or [])
            n_del = len(result.get('retract') or [])
            if n_new or n_del:
                logger.info(
                    f"用户 {user_id} 事实已更新: +{n_new} -{n_del}，"
                    f"现有 {len(self._facts)} 条"
                )
        except Exception as e:
            logger.warning(f"刷新用户事实失败（不影响对话）: {e}")

    # ----------------------------------------------------------
    # 持久化
    # ----------------------------------------------------------

    def _restore(self):
        """从库里恢复最近 max_history 轮对话"""
        try:
            rows = self.store.load_turns(self.session_id, self.max_history)
        except Exception as e:
            logger.warning(f"恢复对话历史失败: {e}")
            return
        self.history = [
            DialogueTurn(
                role=r.get('role', ''),
                content=r.get('content', ''),
                query=r.get('resolved_query') or '',
            )
            for r in rows
            if r.get('content')
        ]
        # 按时间顺序重放用户句，重建候选药 / 当前药 / 章节（不只记最后一味）
        for turn in self.history:
            if turn.role == 'user':
                self._update_working_state(turn.query or turn.content)
        self._rebuild_open_questions()
        if self.history:
            logger.info(f"已从库恢复会话 {self.session_id} 的 {len(self.history)} 条消息")

    def bind_session(self, session_id: str):
        """切换到指定会话（不同会话历史相互隔离），并加载其历史"""
        if not session_id or session_id == self.session_id:
            return
        self.session_id = session_id
        self.history.clear()
        if self.store:
            self.store.touch_session(session_id)
            self._restore()

    def _persist_turn(self, role: str, content: str, resolved_query: str = ''):
        if not (self.store and self.session_id):
            return
        self.store.touch_session(self.session_id)
        self.store.append_turn(self.session_id, role, content, resolved_query)

    # ----------------------------------------------------------
    # 会话摘要（三槽：关注点 / 已问章节 / 未解决问题）
    # ----------------------------------------------------------

    def get_summary_text(self) -> str:
        """返回可直接注入 prompt 的摘要文本；无摘要时返回空串。

        未决问题已进工作状态槽，摘要里不再重复写一遍。
        """
        from memory.summarizer import format_summary
        if not self.summary:
            return ""
        stripped = dict(self.summary)
        stripped["open_questions"] = []
        return format_summary(stripped)

    def schedule_summary(self):
        """按轮次间隔触发后台摘要。

        放在 add_assistant_message 之后调用：此时一轮对话才完整。
        不阻塞回答，失败静默——摘要只是增强，不能影响主流程。
        """
        if not (ENABLE_MEMORY_SUMMARY and self.llm_client and self.session_id):
            return
        if self._total_turns < MEMORY_SUMMARY_MIN_TURNS:
            return
        # 已有摘要才按间隔节流；还没有摘要时允许下一轮立刻重试，
        # 否则一次失败（超时/格式不对）会让摘要永久缺失
        if self.summary and self._total_turns - self._last_summary_turn < MEMORY_SUMMARY_INTERVAL:
            return

        self._last_summary_turn = self._total_turns
        try:
            # 传副本：后台线程读历史时，主线程可能继续追加
            self._mem_executor.submit(
                self._refresh_summary, list(self.history), self.session_id
            )
        except Exception as e:
            logger.warning(f"提交摘要任务失败（不影响对话）: {e}")

    def _refresh_summary(self, history: List[DialogueTurn], session_id: str):
        """后台线程：调 LLM 生成摘要并落库"""
        try:
            from memory.summarizer import extract_summary
            summary = extract_summary(self.llm_client, history)
            if not summary:
                return
            self.summary = summary
            self._merge_summary_open_questions(summary)
            if self.store and session_id:
                self.store.save_summary(session_id, summary)
            logger.info(f"会话 {session_id} 摘要已更新: {summary.get('focus', '')}")
        except Exception as e:
            logger.warning(f"刷新会话摘要失败（不影响对话）: {e}")

    # ----------------------------------------------------------
    # 对话历史管理
    # ----------------------------------------------------------

    def add_user_message(self, content: str, original_query: str = ""):
        """添加用户消息到对话历史"""
        self.history.append(DialogueTurn(
            role="user",
            content=content,
            query=original_query or content,
        ))
        self._trim_history()
        # content 是消解后的查询，原始问题一并落库供回溯
        self._persist_turn('user', content, original_query or content)
        self._update_working_state(original_query or content)
        self._update_working_state(content)

    def add_assistant_message(self, content: str):
        """添加助手消息到对话历史"""
        self.history.append(DialogueTurn(
            role="assistant",
            content=content,
        ))
        self._trim_history()
        self._persist_turn('assistant', content)
        self._total_turns += 1
        # 一轮完整对话后再考虑刷新摘要（内部按轮次间隔节流）
        self.schedule_summary()
        # 长期事实同节奏触发（有事实信号词才调 LLM）
        self.schedule_facts()

    def clear(self):
        """清空对话历史（同时清除持久化轮次）"""
        self.history.clear()
        self.current_drug = None
        self.candidate_drugs = []
        self.current_section = None
        self.open_questions = []
        if self.store and self.session_id:
            try:
                self.store.clear_turns(self.session_id)
            except Exception as e:
                logger.warning(f"清空持久化轮次失败: {e}")

    def _trim_history(self):
        """裁剪对话历史，保留最近 max_history 轮"""
        max_turns = self.max_history * 2  # 每轮 = user + assistant
        if len(self.history) > max_turns:
            self.history = self.history[-max_turns:]

    # ----------------------------------------------------------
    # 获取对话历史（OpenAI 格式）
    # ----------------------------------------------------------

    def get_recent_user_queries(self, limit: int = 2) -> List[str]:
        """最近若干句用户原话（不含助手长回答），供生成 prompt 用。"""
        texts = [
            (turn.query or turn.content).strip()
            for turn in self.history
            if turn.role == "user" and (turn.query or turn.content).strip()
        ]
        return texts[-limit:]

    def get_working_state_text(self) -> str:
        """压缩后的短期工作状态，替代把 5 轮全文塞进 prompt。"""
        parts = []
        if self.current_drug:
            parts.append(f"当前关注：{self.current_drug}")
        if self.candidate_drugs:
            parts.append("最近提到：" + "、".join(self.candidate_drugs))
        if self.current_section:
            parts.append(f"当前章节：{self.current_section}")
        if self.open_questions:
            parts.append("未决：" + "；".join(self.open_questions[:2]))
        return "\n".join(parts)

    def update_open_questions(self, query: str, answered: bool):
        """检索有结果且回答未声明未收录 → 勾掉相关未决；否则记一条。"""
        q = (query or "").strip()
        if not q:
            return
        if answered:
            self.open_questions = [
                o for o in self.open_questions if not self._covers_open(q, o)
            ]
            return
        if any(self._covers_open(q, o) for o in self.open_questions):
            return
        self.open_questions.append(q[:50])
        self.open_questions = self.open_questions[-2:]

    @staticmethod
    def _covers_open(query: str, open_q: str) -> bool:
        if not query or not open_q:
            return False
        return query == open_q or query in open_q or open_q in query

    @staticmethod
    def is_unanswered_answer(text: str) -> bool:
        return "药典中未收录" in (text or "")

    def _rebuild_open_questions(self):
        """从已恢复的历史（及摘要）重建未决槽。"""
        opens: List[str] = []
        last_q = ""
        for turn in self.history:
            if turn.role == "user":
                last_q = (turn.query or turn.content or "").strip()
                continue
            if turn.role != "assistant" or not last_q:
                continue
            if self.is_unanswered_answer(turn.content):
                if last_q not in opens:
                    opens.append(last_q[:50])
            else:
                opens = [o for o in opens if not self._covers_open(last_q, o)]
        self.open_questions = opens[-2:]
        self._merge_summary_open_questions(self.summary)

    def _merge_summary_open_questions(self, summary: Optional[Dict]):
        if not summary:
            return
        for item in summary.get("open_questions") or []:
            q = (item or "").strip()
            if q and not any(self._covers_open(q, o) for o in self.open_questions):
                self.open_questions.append(q[:50])
        self.open_questions = self.open_questions[-2:]

    def get_history_messages(self) -> List[Dict]:
        """
        获取对话历史（OpenAI messages 格式）。

        用于注入到 LLM 的 messages 列表中。

        Returns:
            OpenAI 格式的消息列表
        """
        # 控制上下文窗口大小
        messages = []
        total_chars = 0

        # 从最近的对话开始，向前累加，直到达到窗口限制
        for turn in reversed(self.history):
            if total_chars + len(turn.content) > DIALOGUE_CONTEXT_WINDOW:
                break
            messages.insert(0, {
                "role": turn.role,
                "content": turn.content,
            })
            total_chars += len(turn.content)

        return messages

    # ----------------------------------------------------------
    # 指代消解
    # ----------------------------------------------------------

    def resolve_query(self, current_query: str) -> str:
        """把问句收成可检索的明确问题：填工作状态，规则消解指代/续问。"""
        self._update_working_state(current_query)

        explicit = self._match_all_drugs(current_query) or (
            [self._extract_topic_entity(current_query)]
            if self._extract_topic_entity(current_query) else []
        )
        if explicit and not self._has_coreference(current_query):
            return current_query

        resolved = current_query
        if self._has_coreference(current_query):
            filled = self._fill_coreference(current_query)
            if filled != current_query:
                logger.info(f"指代消解(工作状态): '{current_query}' -> '{filled}'")
                resolved = filled
            elif not self.current_drug:
                resolved = self._llm_resolve(current_query)
        elif self.current_drug and self._is_bare_section_followup(current_query):
            section = self._match_section(current_query) or self.current_section
            if section:
                resolved = f"{self.current_drug}的{section}"
                logger.info(f"续问补全: '{current_query}' -> '{resolved}'")

        return resolved

    def _llm_resolve(self, current_query: str) -> str:
        """焦点全空时才回退模型。"""
        if not self.history or not self.llm_client:
            return current_query
        try:
            from generation.prompts import build_coreference_prompt

            messages = build_coreference_prompt(
                current_query,
                self.get_history_messages(),
                self.get_summary_text() or self.get_working_state_text(),
            )
            resolved = self.llm_client.chat(
                messages, temperature=0.0, max_tokens=1024,
            ).strip()
            if resolved and len(resolved) < len(current_query) * 3:
                logger.info(f"指代消解(LLM兜底): '{current_query}' -> '{resolved}'")
                return resolved
        except Exception as e:
            logger.warning(f"指代消解失败: {e}，使用原始查询")
        return current_query

    # 指代词表：长的排在前面，替换时避免「它」先把「它们」截断
    COREFERENCE_WORDS = (
        "前面提到的", "刚才说的", "这种药材", "这个药", "这种药",
        "该药材", "这两种", "这两个", "两者", "它们",
        "前面那个", "后面那个", "前者", "后者",
        "该药", "上述", "它",
    )

    def _has_coreference(self, query: str) -> bool:
        """
        快速检查查询中是否包含可能的指代词。

        Args:
            query: 用户查询

        Returns:
            是否包含指代词
        """
        # 「其他 / 其它」里的「它」不是指代，先剔掉再判断
        text = query.replace("其他", "").replace("其它", "")
        return any(word in text for word in self.COREFERENCE_WORDS)

    def _match_drug(self, text: str) -> Optional[str]:
        """从文本里找出药典药名（按长度降序匹配，优先长名，如「人参叶」优于「人参」）"""
        names = self._match_all_drugs(text)
        return names[-1] if names else None

    def _match_all_drugs(self, text: str) -> List[str]:
        """按出现顺序找出问句里所有药典药名；长名优先，避免「人参叶」再拆出「人参」。"""
        if not text or not self.drug_names:
            return []
        plain = text.replace(" ", "")
        spans = []
        for name in self.drug_names:
            if not name:
                continue
            start = 0
            while True:
                i = plain.find(name, start)
                if i < 0:
                    break
                overlap = any(i < end and i + len(name) > beg for beg, end, _ in spans)
                if not overlap:
                    spans.append((i, i + len(name), name))
                start = i + 1
        spans.sort(key=lambda x: x[0])
        return [name for _, _, name in spans]

    def _build_section_aliases(self) -> List[tuple]:
        mapping = {marker: marker for marker in SECTION_MARKERS}
        mapping.update({
            "性味": "性味与归经", "归经": "性味与归经", "性味归经": "性味与归经",
            "功效": "功能与主治", "主治": "功能与主治", "功能主治": "功能与主治",
            "作用": "功能与主治", "疗效": "功能与主治",
            "用法": "用法与用量", "用量": "用法与用量", "用法用量": "用法与用量",
            "服用方法": "用法与用量",
            "测定": "含量测定", "含量": "含量测定",
            "保存": "贮藏", "储藏": "贮藏", "存放": "贮藏",
            "外观": "性状", "形状": "性状", "禁忌": "注意",
        })
        return sorted(mapping.items(), key=lambda kv: len(kv[0]), reverse=True)

    def _match_section(self, text: str) -> Optional[str]:
        if not text:
            return None
        plain = text.replace(" ", "")
        for alias, standard in self._section_aliases:
            if alias in plain:
                return standard
        return None

    def _update_working_state(self, text: str) -> None:
        """用一句话刷新候选药 / 当前药 / 章节。无新实体时不改药名槽。"""
        if not text:
            return
        names = self._match_all_drugs(text)
        if not names:
            topic = self._extract_topic_entity(text)
            if topic:
                names = [topic]
        for name in names:
            if name in self.candidate_drugs:
                self.candidate_drugs.remove(name)
            self.candidate_drugs.append(name)
        if len(self.candidate_drugs) > 3:
            self.candidate_drugs = self.candidate_drugs[-3:]
        if names:
            self.current_drug = names[-1]
        section = self._match_section(text)
        if section:
            self.current_section = section

    def _fill_coreference(self, query: str) -> str:
        """按工作状态把指代词换成药名；它们/前者/后者走候选列表。"""
        current = self.current_drug or ""
        former = self.candidate_drugs[0] if self.candidate_drugs else current
        latter = self.candidate_drugs[-1] if self.candidate_drugs else current
        pair = "和".join(self.candidate_drugs) if len(self.candidate_drugs) >= 2 else current
        replacements = (
            ("前面提到的", current), ("刚才说的", current),
            ("这种药材", current), ("这个药", current), ("这种药", current),
            ("该药材", current),
            ("这两种", pair), ("这两个", pair), ("两者", pair), ("它们", pair),
            ("前面那个", former), ("前者", former),
            ("后面那个", latter), ("后者", latter),
            ("该药", current), ("上述", current), ("它", current),
        )
        for word, target in replacements:
            if target and word in query:
                return query.replace(word, target, 1)
        return query

    def _is_bare_section_followup(self, query: str) -> bool:
        """「那用量呢」这类：去掉续问外壳后只剩章节名。"""
        if self._match_drug(query) or self._extract_topic_entity(query):
            return False
        q = query.strip().strip("？?").strip()
        for prefix in ("那么", "那", "还有"):
            if q.startswith(prefix):
                q = q[len(prefix):]
                break
        q = q.replace("它的", "").replace("这个药的", "").replace("的", "")
        for suffix in ("怎么样", "如何", "呢", "吗"):
            if q.endswith(suffix):
                q = q[: -len(suffix)]
        q = q.strip()
        if not q:
            return False
        return any(q == alias for alias, _ in self._section_aliases)

    # 话题实体抽取的排除词：延续问句的主语不是实体，不许抢焦点。
    # 属性/章节词（「味道怎么样」「禁忌呢」）、人群/条件词（「孕妇能吃吗」）、
    # 泛指/疑问词都在这里。
    _TOPIC_NON_ENTITIES = frozenset({
        # 属性 / 药典章节
        "味道", "口味", "气味", "颜色", "性状", "禁忌", "副作用", "用法", "用量",
        "价格", "价钱", "性味", "归经", "功效", "功能", "主治", "作用", "疗效",
        "效果", "药效", "毒性", "不良反应", "人群", "服用", "吃法", "服法",
        "保存", "存放", "产地", "成分", "含量", "营养", "药性", "药理", "配伍",
        "注意", "事项", "宜忌", "适应症", "疗程", "剂量", "规格", "鉴别",
        "检查", "炮制", "贮藏", "来源", "类别", "品种", "药材", "药品", "药物",
        "中药", "西药", "补品", "东西", "方法", "说明书", "包装", "保质期",
        # 剂型（「口服液说明书」是延续问句，不是新话题）
        "口服液", "胶囊", "颗粒", "冲剂", "糖浆", "药片", "丸剂", "制剂",
        # 人群 / 条件 / 状态
        "孕妇", "产妇", "哺乳", "经期", "月经", "儿童", "小孩", "孩子", "婴儿",
        "老人", "成人", "空腹", "饭前", "饭后", "睡前", "体质", "过敏", "有毒",
        "小时", "分钟",
        # 疑问 / 泛指
        "什么", "怎么", "如何", "多少", "哪个", "哪些", "这个", "那个", "这种",
        "其他", "其它", "前面", "刚才", "上述", "为什么", "是不是", "能不能",
        "有没有", "可以",
    })

    # 句首客套前缀：剥掉后才找话题实体（「请问黄麻什么口味」→「黄麻」）
    _TOPIC_FILLER_PREFIXES = (
        "请问", "你好", "您好", "我想问", "想问一下", "问一下", "麻烦", "请教",
    )

    # 句首封闭类词：这些不是话题，跳过它们找第一个名词
    # （代词「那个」、数量词「3克」、助词/连词/标点等）
    _TOPIC_SKIP_FLAGS = frozenset("rmyqxcupdt")

    def _extract_topic_entity(self, text: str) -> Optional[str]:
        """
        从文本里启发式抽取「话题实体」，可能是药典外的（如「黄麻」——
        药典里只有「麻黄」，`_match_drug` 认不出它）。

        规则：剥掉客套前缀后，跳过句首封闭类词（「那个」「3克」），
        取第一个名词——
        - 名词且不在排除词表 → 视作新话题实体（「黄麻什么口味」→「黄麻」，
          「黄麻叶怎么吃」→「黄麻叶」）；
        - 落在排除词表里，或第一个实词不是名词 → 这是延续问句
          （「孕妇能吃吗」「味道怎么样」「保存方法」），返回 None，焦点保持不变。

        确定性规则，不调模型。
        """
        if not text:
            return None
        # 含指代词的句子不是引入新话题（"它"指什么由焦点槽回答）
        if self._has_coreference(text):
            return None
        plain = text.replace(" ", "")
        for prefix in self._TOPIC_FILLER_PREFIXES:
            if plain.startswith(prefix):
                plain = plain[len(prefix):]
                break
        if not plain:
            return None
        try:
            import jieba.posseg as pseg
        except ImportError:
            return None

        candidate = ""
        for word, flag in pseg.cut(plain):
            w = word.strip()
            if not w:
                continue
            if not candidate:
                # 还没找到实体：跳过句首封闭类词与单字碎片（「3克」的「克」）
                if flag[0] in self._TOPIC_SKIP_FLAGS or len(w) < 2:
                    continue
                # 第一个实词不是名词 → 动词/形容词开头，是延续问句
                if not flag.startswith("n"):
                    return None
                if w in self._TOPIC_NON_ENTITIES:
                    return None
                candidate = w
                continue
            # 已有候选：相邻名词合并（「黄麻」+「叶」→「黄麻叶」）
            if flag.startswith("n") and w not in self._TOPIC_NON_ENTITIES \
                    and len(candidate) + len(w) <= 6:
                candidate += w
            else:
                break
        return candidate or None

    def _replace_coreference(self, query: str, drug: str) -> str:
        """兼容旧测试：把第一个指代词换成指定药名。"""
        for word in self.COREFERENCE_WORDS:
            if word in query:
                return query.replace(word, drug, 1)
        return query

    # ----------------------------------------------------------
    # 状态查询
    # ----------------------------------------------------------

    def get_last_drug_name(self) -> Optional[str]:
        """
        从对话历史中提取最近提到的药品名。

        用于辅助检索过滤。

        Returns:
            最近的药品名（如无则返回 None）
        """
        # 从最近的用户查询中查找药品名
        for turn in reversed(self.history):
            if turn.role == "user":
                # 简单策略：从查询文本中提取引号内的内容或已知药品名
                # 更精确的药品名提取由 QueryParser 完成
                return turn.query
        return None

    @property
    def turn_count(self) -> int:
        """当前对话轮数"""
        return len(self.history) // 2

    def __repr__(self) -> str:
        return f"DialogueManager(turns={self.turn_count}, max_history={self.max_history})"
