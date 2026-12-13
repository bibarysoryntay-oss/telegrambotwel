import asyncio
from datetime import timedelta

from welcome_responder.db import now
from welcome_responder.poller import InstagramPoller, parse_ts

from tests.test_responder import FakeIG, make

ME = "ME"


def ts(delta_sec: int) -> str:
    return (now() + timedelta(seconds=delta_sec)).strftime("%Y-%m-%dT%H:%M:%S+0000")


class FakeGraph(FakeIG):
    """FakeIG + чтение: посты, комментарии, переписки. Отправленное ботом появляется в переписке."""

    def __init__(self):
        super().__init__()
        self.media = {"M1": []}
        self.convs = {"C1": []}
        self.conv_updated = {"C1": ts(-3600)}
        self.user_conv = {"U1": "C1"}

    def add_comment(self, cid, user, text, age=0):
        self.media["M1"].append({"id": cid, "text": text, "timestamp": ts(-age),
                                 "from": {"id": user, "username": user.lower()}})

    def add_msg(self, mid, frm, to, text, age=0):
        conv = self.user_conv[to if frm == ME else frm]
        self.convs[conv].insert(0, {"id": mid, "created_time": ts(-age), "message": text,
                                    "from": {"id": frm, "username": frm.lower()},
                                    "to": {"data": [{"id": to, "username": to.lower()}]}})
        self.conv_updated[conv] = ts(-age)

    async def send_dm(self, user_id, text):
        mids = await super().send_dm(user_id, text)
        self.add_msg(mids[0], ME, user_id, text)
        return mids

    async def recent_media(self, ig_user_id, limit=10):
        return [{"id": m, "comments_count": len(c)} for m, c in self.media.items()]

    async def media_comments(self, media_id, limit=50):
        return list(self.media[media_id])

    async def conversations(self, limit=20):
        return [{"id": c, "updated_time": self.conv_updated[c]} for c in self.convs]

    async def conversation_messages(self, cid, limit=10):
        return list(self.convs[cid])


def setup(tmp_path):
    r, _, notes = make(tmp_path)
    ig = FakeGraph()
    r.ig = ig
    r.echo_delay = 0
    p = InstagramPoller(ig, r.db, r, ME, 0.01, r.notify)
    return r, ig, p, notes


def test_parse_ts():
    assert parse_ts("2026-12-13T10:00:00+0000").utcoffset().total_seconds() == 0


def test_old_items_ignored_new_comment_answered_once(tmp_path):
    async def go():
        r, ig, p, notes = setup(tmp_path)
        ig.add_comment("c0", "U9", "Ташкент", age=600)       # было до первого запуска
        ig.add_msg("old", "U1", ME, "Ташкент", age=600)
        assert await p.poll_once() == 0
        await asyncio.sleep(1.1)                             # время в базе хранится с точностью до секунды
        ig.add_comment("c1", "U2", "Ташкент")
        assert await p.poll_once() == 1
        assert len(ig.comments) == 1 and ig.comments[0][0] == "c1" and len(ig.private) == 1
        assert await p.poll_once() == 0                      # повторно не обрабатывается
        assert len(ig.comments) == 1
    asyncio.run(go())


def test_dm_code_word_then_phone_via_polling(tmp_path):
    async def go():
        r, ig, p, notes = setup(tmp_path)
        await p.poll_once()
        await asyncio.sleep(1.1)
        ig.add_msg("m1", "U1", ME, "Әмірсой")
        await p.poll_once()
        await asyncio.sleep(0.2)                             # debounce + отложенный ответ (в тестах — доли секунды)
        assert len(ig.dms) == 1 and "номеріңізді" in ig.dms[0][1]
        await p.poll_once()                                  # наш ответ вернулся в переписке — это не менеджер
        assert not r.db.is_human("U1")
        ig.add_msg("m2", "U1", ME, "87771234567")
        await p.poll_once()
        await asyncio.sleep(0.1)
        assert ig.dms[-1][1] == r.phone_reply
        assert "Телефон: +77771234567" in notes[-1][0] and "Амирсой" in notes[-1][0]
    asyncio.run(go())


def test_reply_from_instagram_app_pauses_bot(tmp_path):
    async def go():
        r, ig, p, notes = setup(tmp_path)
        await p.poll_once()
        await asyncio.sleep(1.1)
        ig.add_msg("h1", ME, "U1", "Сәлеметсіз бе, менеджер Айгерим")   # менеджер ответил из приложения
        await p.poll_once()
        assert r.db.is_human("U1")
        ig.add_msg("m3", "U1", ME, "Ташкент")
        await p.poll_once()
        await asyncio.sleep(0.2)
        assert ig.dms == []                                  # бот не вмешивается в диалог менеджера
    asyncio.run(go())


def test_errors_are_reported_after_several_failures(tmp_path):
    async def go():
        r, ig, p, notes = setup(tmp_path)

        async def boom(*a, **k):
            raise RuntimeError("HTTP 400: Error validating access token")
        ig.recent_media = boom
        task = asyncio.create_task(p.run())
        await asyncio.sleep(1.5)
        task.cancel()
        assert any("истёкший токен" in t for t, _ in notes)
    asyncio.run(go())
