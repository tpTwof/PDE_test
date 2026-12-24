import unittest

from backend.agent.service import begin
from backend.conversation import crud, service


class ConversationTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancel_first_turn_discards_empty_conversation(self):
        session = {"convs": {}, "turns": {}, "sources": {}}
        stream = begin("first", None, "sid", session)
        event, _ = await anext(stream)
        self.assertEqual(event, "start")
        await stream.aclose()
        self.assertEqual(session["convs"], {})
        self.assertEqual(session["turns"], {})

    async def test_cancel_follow_up_preserves_history_and_unlocks_conversation(self):
        session = {"convs": {}, "turns": {}, "sources": {}}
        cid, turn, _ = crud.start_turn(session, None, "first")
        crud.save_turn(session, cid, turn, "first", [], [], {}, None)
        crud.finish_turn(session, cid, turn)

        stream = begin("second", cid, "sid", session)
        await anext(stream)
        await stream.aclose()
        self.assertEqual(
            service.history(session), [{"id": cid, "title": "first", "count": 1}]
        )
        self.assertEqual(session["turns"], {turn: []})
        service.delete(cid, session)
        self.assertEqual(session["turns"], {})
