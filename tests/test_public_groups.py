import tempfile
import unittest
import uuid

from reign.team_store import TeamStore, TeamError, owner_identity


class PublicGroups(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = TeamStore(temp.name, bytes(range(32)))
        self.store.initialize()
        self.owner = owner_identity()
        self.legacy = self.store.create_room(self.owner, "Internal")["room"]["id"]
        self.password = "synthetic password for tests only"
        self.a = self.store.signup("A@example.org", "Alice", self.password)
        self.b = self.store.signup("b@example.org", "Bob", self.password)
        self.chat = self.store.overview(self.a)["rooms"][0]["id"]

    def test_login_and_boundaries(self):
        store = self.store
        self.assertEqual(store.authenticate("a@example.org", self.password), self.a)
        self.assertTrue(self.a["workspace_only"])
        self.assertFalse(store.console_access(self.a["id"], 1))
        self.assertEqual(len(store.overview(self.a)["members"]), 1)
        self.assertEqual(len(store.overview(self.owner)["rooms"]), 1)
        with self.assertRaises(TeamError):
            store.signup("a@example.org", "Copy", self.password)
        for actor, rid in [(self.a, self.legacy), (self.b, self.chat), (self.owner, self.chat)]:
            for read in (store.authorize_room, store.events, store.room_context, store.browser_binding):
                with self.assertRaises(TeamError):
                    read(actor, rid)
            with self.assertRaises(TeamError):
                store.save_document(actor, rid, "Title", "Contents", client_id=str(uuid.uuid4()))
        with self.assertRaises(TeamError):
            store.browser_binding(self.a, self.chat)
        with self.assertRaises(TeamError):
            store.group_link(self.owner, self.legacy)

    def test_invite_and_shared_replies(self):
        store = self.store
        token = store.group_link(self.a, self.chat)["token"]
        store.join_group(self.b, token)
        with self.assertRaises(TeamError):
            store.join_group(self.owner, token)
        with self.assertRaises(TeamError):
            store.group_link(self.b, self.chat)
        for actor in (self.a, self.b):
            sent = store.append_message(actor, self.chat, {"text":"Hello", "ask_reign":True,
                "speak":True, "client_message_id":str(uuid.uuid4())})
            store.finish_run(actor, self.chat, sent["run_id"], {"text":"Hi", "audio_id":str(uuid.uuid4())})
        saved = store.events(self.a, self.chat)["events"]
        self.assertEqual(saved, store.events(self.b, self.chat)["events"])
        self.assertEqual(sum("audio_id" in event["data"] for event in saved), 2)
        store.join_group(self.owner, store.group_link(self.a, self.chat)["token"])
        self.assertEqual(store.events(self.owner, self.chat)["events"], saved)
        with self.assertRaises(TeamError):
            store.events(self.b, self.legacy)

    def test_expiry(self):
        link = self.store.group_link(self.a, self.chat)
        self.store.clock = lambda: 4000000000
        with self.assertRaises(TeamError):
            self.store.join_group(self.b, link["token"])
