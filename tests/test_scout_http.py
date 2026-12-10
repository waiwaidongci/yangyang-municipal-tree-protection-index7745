import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from http.client import HTTPConnection

from service.application import Application
from service.domain import workflow
from service.http_api import ApiServer


class ScoutHttpContracts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.app = Application(Path(directory.name) / "scout-api.sqlite", workflow.configure,
                              workflow.ACTIONS, workflow.REPLAY_ACTIONS)
        cls.api = ApiServer(("127.0.0.1", 0), cls.app)
        cls.addClassCleanup(cls.api.server_close)
        worker = Thread(target=cls.api.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        worker.start()
        cls.addClassCleanup(worker.join, 2)
        cls.addClassCleanup(cls.api.shutdown)
        cls._seed()

    @classmethod
    def _seed(cls):
        cls.post("stage-tree-protection-drawings", {
            "edition": "http-trees", "source": "http trees", "entries": [
                {"id": "willow-row", "revision": 1, "scope": "sc", "kind": "restriction",
                 "tree": "willow", "center": [0, 100], "radius_cm": 100,
                 "from": "2026-08-01", "until": "2026-11-01", "plan": "x"},
                {"id": "elm-row", "revision": 1, "scope": "sc", "kind": "restriction",
                 "tree": "elm", "center": [500, 100], "radius_cm": 100,
                 "from": "2026-08-01", "until": "2026-11-01", "plan": "x"}]})
        cls.post("publish-tree-protection-index",
                 {"edition": "http-trees", "expected_generation": 0})
        cls.post("register-scout-network", {
            "network": "http-net", "scope": "sc", "day": "2026-09-02",
            "nodes": ["mouth", "site"], "start": "mouth", "goal": "site",
            "edges": [
                {"edge": "west", "tail": "mouth", "head": "site", "hours": 1,
                 "alignment": [[-200, 100], [200, 100]]},
                {"edge": "east", "tail": "mouth", "head": "site", "hours": 1,
                 "alignment": [[300, 100], [700, 100]]},
                {"edge": "ridge", "tail": "mouth", "head": "site", "hours": 3,
                 "alignment": [[-200, -900], [700, -900]]}]})
        cls.post("register-scout-regimes", {"network": "http-net", "regimes": [
            {"regime": "red", "signs": {"mouth": "red", "site": "red"}, "closed_edges": ["east"]},
            {"regime": "blue", "signs": {"mouth": "blue", "site": "blue"}, "closed_edges": ["west"]}]})

    @classmethod
    def post(cls, action, body, key=None):
        conn = HTTPConnection(*cls.api.server_address, timeout=3)
        headers = {"Content-Type": "application/json"}
        if key:
            headers["Idempotency-Key"] = key
        conn.request("POST", f"/v1/actions/{action}", json.dumps(body).encode(), headers)
        response = conn.getresponse()
        payload = json.loads(response.read())
        conn.close()
        return response.status, payload

    def open_order(self, order_id):
        status, _ = self.post("open-scout-order",
                              {"scout_order": order_id, "network": "http-net",
                               "people_limit": 2, "hours_limit": 1})
        self.assertEqual(status, 200)

    def test_scout_actions_are_discoverable(self):
        conn = HTTPConnection(*self.api.server_address, timeout=3)
        conn.request("GET", "/v1/actions")
        actions = json.loads(conn.getresponse().read())["actions"]
        conn.close()
        for action in ("open-scout-order", "submit-scout-ticket", "correct-scout-order"):
            self.assertIn(action, actions)

    def test_ticket_idempotency_key_replays_without_extra_hours(self):
        self.open_order("replay-order")
        body = {"scout_order": "replay-order", "edge": "west",
                "departure_color": "red", "arrival_color": "red"}
        first_status, first = self.post("submit-scout-ticket", body, "replay-ticket-key")
        replay_status, replay = self.post("submit-scout-ticket", body, "replay-ticket-key")
        self.assertEqual((first_status, replay_status), (200, 200))
        self.assertFalse(first["replayed"])
        self.assertTrue(replay["replayed"])
        self.assertEqual(first["result"], replay["result"])
        _status, order = self.post("read-scout-order", {"scout_order": "replay-order"})
        self.assertEqual(len(order["result"]["tickets"]), 1)
        self.assertEqual(order["result"]["tickets"][0]["trees"], ["willow"])

    def test_same_key_with_other_payload_conflicts(self):
        self.open_order("conflict-order")
        # Reserve the key on the west ticket, then present a different east payload.
        self.post("submit-scout-ticket",
                  {"scout_order": "conflict-order", "edge": "west",
                   "departure_color": "red", "arrival_color": "red"}, "conflict-ticket-key")
        status, payload = self.post("submit-scout-ticket", {
            "scout_order": "conflict-order", "edge": "east",
            "departure_color": "blue", "arrival_color": "blue"}, "conflict-ticket-key")
        self.assertEqual(status, 409)
        self.assertEqual(payload["error"]["code"], "request_conflict")


if __name__ == "__main__":
    unittest.main()
