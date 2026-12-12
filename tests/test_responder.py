import asyncio
import hashlib
import hmac
from dataclasses import replace
from pathlib import Path

from welcome_responder.brain import Decision
from welcome_responder.config import ResponderSettings
from welcome_responder.db import DB
from welcome_responder.instagram import split_dm
from welcome_responder.rules import Rule, find_rule, load_rules
from welcome_responder.service import Responder
from welcome_responder.webhook import Comment, DirectMessage, parse_events, verify_signature

ROOT = Path(__file__).resolve().parent.parent
COMMENTS = {"Написали вам в дайрект 📩", "Сізге дайректке жаздық 📩", "Дайректке жаздық, қарап көріңіз 📩"}


# ---------------------------------------------------------------- правила
def test_keywords_match_whole_words_and_plus():
    price = Rule("Цена", ["цена", "сколько стоит", "баға"])
    plus = Rule("Плюс", ["+"])
    assert price.matches("А ЦЕНА какая?")
    assert price.matches("скажите, сколько  стоит тур")
    assert price.matches("Баға қанша?")
    assert not price.matches("отличная оценка")
    assert plus.matches("+") and plus.matches("+++") and plus.matches("хочу +")
    assert not plus.matches("+7 777 123 45 67") and not plus.matches("2+2")


def test_first_rule_wins_and_channels():
    rules = [Rule("thanks", ["спасибо"], channels=("comments",)), Rule("price", ["цена"])]
    assert find_rule(rules, "спасибо, цена?", "comments").name == "thanks"
    assert find_rule(rules, "спасибо, цена?", "messages").name == "price"


def test_default_replies_file_is_valid():
    rules = load_rules(ROOT / "replies.yaml")
    assert rules and all(r.keywords and (r.dm or r.comment_reply) for r in rules)
    assert find_rule(rules, "Ташкент", "comments").name == "Ташкент"
    for word in ["Амирсой", "Әмірсой", "Әмірсай", "амирсай"]:
        assert find_rule(rules, word, "comments").name == "Амирсой"
    for text in ["+", "Инфо керек", "Толығырақ ақпарат берсеңіздер"]:
        assert find_rule(rules, text, "messages").name == "Инфо / плюс"
    assert find_rule(rules, "мой телефон +7 777 123 45 67", "messages") is None


# ---------------------------------------------------------------- вебхуки
def test_signature():
    body = b'{"a":1}'
    sig = "sha256=" + hmac.new(b"secret", body, hashlib.sha256).hexdigest()
    assert verify_signature("secret", body, sig)
    assert not verify_signature("secret", body, "sha256=00")
    assert not verify_signature("secret", body, None)


def test_parse_dm_echo_and_comment():
    payload = {"object": "instagram", "entry": [{
        "id": "ME",
        "messaging": [
            {"sender": {"id": "U1"}, "recipient": {"id": "ME"}, "message": {"mid": "m1", "text": "Цена?"}},
            {"sender": {"id": "ME"}, "recipient": {"id": "U1"}, "message": {"mid": "m2", "text": "ok", "is_echo": True}},
            {"sender": {"id": "U1"}, "recipient": {"id": "ME"}, "read": {"mid": "m2"}},
        ],
        "changes": [
            {"field": "comments", "value": {"id": "c1", "text": "+", "from": {"id": "U2", "username": "anna"},
                                            "media": {"id": "M1"}}},
            {"field": "comments", "value": {"id": "c2", "text": "Спасибо!", "from": {"id": "ME", "username": "wt"}}},
        ],
    }]}
    ev = parse_events(payload, "ME")
    assert ev[0] == DirectMessage("m1", "U1", "Цена?")
    assert ev[1].is_echo and ev[1].user_id == "U1"
    assert ev[2] == Comment("c1", "U2", "anna", "+", "M1", "")
    assert len(ev) == 3  # прочтение и наш собственный комментарий пропущены


def test_split_dm():
    parts = split_dm("слово " * 400, 1000)
    assert all(len(p) <= 1000 for p in parts) and len(parts) == 3


# ---------------------------------------------------------------- сценарии
class FakeIG:
    def __init__(self):
        self.dms, self.private, self.comments = [], [], []
        self.n = 0

    async def send_dm(self, user_id, text):
        self.n += 1
        self.dms.append((user_id, text))
        return [f"out{self.n}"]

    async def private_reply(self, comment_id, text):
        self.n += 1
        self.private.append((comment_id, text))
        return [f"out{self.n}"]

    async def reply_comment(self, comment_id, text):
        self.comments.append((comment_id, text))
        return "r1"

    async def username(self, user_id):
        return "tourist"


class FakeBrain:
    def __init__(self, decision):
        self.decision = decision
        self.calls = []

    def update_knowledge(self, *a):
        pass

    async def decide(self, channel, text, history, context=""):
        self.calls.append((channel, text, history))
        return self.decision


def make(tmp_path, brain=None):
    s = replace(ResponderSettings(), db_path=tmp_path / "r.db", rules_path=ROOT / "replies.yaml",
                faq_path=tmp_path / "none.md", debounce_seconds=0.01, notify_all=False)
    notes = []

    async def notify(text, buttons):
        notes.append((text, buttons))

    ig = FakeIG()
    r = Responder(s, DB(s.db_path), ig, notify, brain)
    for rule in r.rules:
        rule.dm_delay = 0.03 if rule.dm_delay else 0
    return r, ig, notes


async def _drain():
    await asyncio.sleep(0.05)


def test_comment_keyword_gets_public_and_private_reply(tmp_path):
    async def go():
        r, ig, notes = make(tmp_path)
        c = Comment("c1", "U2", "anna", "Инфо керек", "M1")
        await r.on_comment(c)
        await r.on_comment(c)  # повтор вебхука игнорируется
        assert len(ig.comments) == 1 and ig.comments[0][1] in COMMENTS
        assert len(ig.private) == 1 and "номеріңізді қалдырсаңыз" in ig.private[0][1]
        assert len(notes) == 1 and "Заявка" in notes[0][0]
        # второй комментарий того же человека: публичный ответ есть, директ повторно не шлём
        await r.on_comment(Comment("c2", "U2", "anna", "+", "M2"))
        assert len(ig.comments) == 2 and len(ig.private) == 1
    asyncio.run(go())


def test_dm_keyword_debounced_into_one_reply(tmp_path):
    async def go():
        r, ig, notes = make(tmp_path)
        await r.on_dm(DirectMessage("m1", "U1", "Здравствуйте"))
        await r.on_dm(DirectMessage("m2", "U1", "+"))
        await asyncio.sleep(0.1)
        assert len(ig.dms) == 1 and "оставить свой номер" in ig.dms[0][1]
    asyncio.run(go())


def test_dm_without_rule_goes_to_claude_and_handoff_pauses_bot(tmp_path):
    async def go():
        brain = FakeBrain(Decision("handoff", reply="Уточню у менеджера 🙏", handoff_reason="Спрашивает про визу в Китай"))
        r, ig, notes = make(tmp_path, brain)
        await r.on_dm(DirectMessage("m1", "U1", "Нужна ли виза в Китай?"))
        await _drain()
        assert ig.dms == [("U1", "Уточню у менеджера 🙏")]
        assert "Нужен менеджер" in notes[0][0] and r.db.is_human("U1")
        # пока диалог у менеджера, бот молчит и только пересылает
        await r.on_dm(DirectMessage("m2", "U1", "Ташкент"))
        await _drain()
        assert len(ig.dms) == 1 and "ведёт менеджер" in notes[-1][0]
        # менеджер отвечает из Telegram
        link_id = int(notes[-1][1][0][0][1].split(":")[1])
        await r.manager_reply(link_id, "Виза нужна, поможем оформить")
        assert ig.dms[-1] == ("U1", "Виза нужна, поможем оформить")
    asyncio.run(go())


def test_human_reply_from_instagram_app_pauses_bot(tmp_path):
    async def go():
        r, ig, notes = make(tmp_path)
        await r.on_dm(DirectMessage("m1", "U1", "Ташкент"))
        await asyncio.sleep(0.1)
        # эхо нашего же сообщения — не пауза
        r.echo_delay = 0
        await r._on_echo(DirectMessage("out1", "U1", ig.dms[0][1], is_echo=True))
        assert not r.db.is_human("U1")
        await r._on_echo(DirectMessage("human1", "U1", "Здравствуйте, это Айгерим", is_echo=True))
        assert r.db.is_human("U1")
    asyncio.run(go())


def test_disabled_bot_does_not_reply(tmp_path):
    async def go():
        r, ig, notes = make(tmp_path)
        r.db.set_flag("enabled", False)
        await r.on_comment(Comment("c1", "U2", "anna", "+"))
        await r.on_dm(DirectMessage("m1", "U1", "Ташкент"))
        await asyncio.sleep(0.1)
        assert not ig.comments and not ig.dms and not ig.private
    asyncio.run(go())


# ---------------------------------------------------------------- кодовые слова и номер телефона
from welcome_responder.rules import find_phone  # noqa: E402


def test_find_phone():
    assert find_phone("мой номер 8 777 123 45 67") == "+77771234567"
    assert find_phone("+7(701)1234567") == "+77011234567"
    assert find_phone("+998 90 123 45 67") == "+998901234567"
    assert find_phone("Ташкент, 2 взрослых, 25.12–05.01, бюджет 500000") == ""


def _fast(r):
    for rule in r.rules:
        if rule.dm_delay:
            rule.dm_delay = 0.05


def test_code_word_in_comment_replies_publicly_and_in_dm_at_once(tmp_path):
    async def go():
        r, ig, notes = make(tmp_path)
        await r.on_comment(Comment("c1", "U2", "anna", "Ташкент", "M1"))
        assert len(ig.comments) == 1 and ig.comments[0][1] in COMMENTS
        assert len(ig.private) == 1 and "оставить свой номер" in ig.private[0][1]
    asyncio.run(go())


def test_code_word_in_dm_answered_after_delay(tmp_path):
    async def go():
        r, ig, notes = make(tmp_path)
        _fast(r)
        await r.on_dm(DirectMessage("m1", "U1", "Әмірсой, Жаңа жыл"))
        await asyncio.sleep(0.03)
        assert ig.dms == []                      # не сразу
        await asyncio.sleep(0.1)
        assert len(ig.dms) == 1 and "номеріңізді" in ig.dms[0][1]
        assert "Заявка" in notes[-1][0]
    asyncio.run(go())


def test_phone_before_delay_cancels_question_and_notifies_manager(tmp_path):
    async def go():
        brain = FakeBrain(Decision("reply", reply="не должен вызываться"))
        r, ig, notes = make(tmp_path, brain)
        _fast(r)
        r.s = replace(r.s, debounce_seconds=0.005)
        await r.on_dm(DirectMessage("m1", "U1", "Ташкент"))
        await asyncio.sleep(0.02)
        await r.on_dm(DirectMessage("m2", "U1", "87771234567 Айгерим"))
        await asyncio.sleep(0.15)
        assert [t for _, t in ig.dms] == [r.phone_reply]   # вопрос про номер не отправлен
        assert "Телефон: +77771234567" in notes[-1][0] and "Направление: Узбекистан (Ташкент)" in notes[-1][0]
        assert r.db.is_human("U1") and not brain.calls
    asyncio.run(go())


def test_phone_after_comment_code_word_keeps_interest(tmp_path):
    async def go():
        r, ig, notes = make(tmp_path)
        await r.on_comment(Comment("c1", "U2", "anna", "амирсай", "M1"))
        await r.on_dm(DirectMessage("m1", "U2", "+7 701 123 45 67"))
        await _drain()
        assert ig.dms[-1][1] == r.phone_reply
        assert "+77011234567" in notes[-1][0] and "Узбекистан (Амирсой)" in notes[-1][0]
    asyncio.run(go())


def test_without_ai_unmatched_dm_goes_to_manager_but_bot_stays_active(tmp_path):
    async def go():
        r, ig, notes = make(tmp_path)          # brain=None — режим «только готовые тексты»
        await r.on_dm(DirectMessage("m1", "U1", "Здравствуйте, есть туры в Египет?"))
        await _drain()
        assert ig.dms == [] and "Готового ответа нет" in notes[-1][0]
        assert not r.db.is_human("U1")
        await r.on_dm(DirectMessage("m2", "U1", "Ташкент"))
        await asyncio.sleep(0.1)
        assert len(ig.dms) == 1                # правило всё равно срабатывает
    asyncio.run(go())
