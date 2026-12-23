"""Offline checks for client context, response validation and episode isolation."""
import base64
import contextlib
import io
import json
import unittest
from unittest.mock import patch

from . import client, server
from .test_client import JOB, LOOPBACK, answer


def request(step, last="forward"):
    image = b"\xff\xd8" + bytes([step]) + b"\xff\xd9"
    return dict(JOB, step=step, id=f"{step:032x}", jpeg=base64.b64encode(image).decode(),
                history=[] if step == 1 else [dict(action=last, ticks=5)])


class MemoryTests(unittest.TestCase):
    def setUp(self):
        http = patch.object(client, "HTTPConnection")
        self.addCleanup(http.stop)
        self.conn = http.start().return_value
        self.response = self.conn.getresponse.return_value.__enter__.return_value
        self.response.status = 200

    def post(self, api, req, action="forward", **extras):
        raw = dict(action=action, ticks=0 if action == "stop" else 5, **extras)
        self.response.read.return_value = answer(json.dumps(raw))
        result = api.exchange(req)
        self.assertNotIn("memory", result)
        self.assertEqual(result["action"], action)
        messages = json.loads(self.conn.request.call_args.kwargs["body"])["messages"]
        parts = messages[1]["content"]
        self.assertEqual(parts[-2]["text"], f"Current step {req['step']}")
        self.assertEqual(parts[-1], client._image(req["jpeg"]))
        self.assertNotIn("route", json.loads(parts[0]["text"]))
        return parts

    def test_visual_window_and_reset(self):
        api = client.ChatClient(LOOPBACK, memory="visual")
        for step in range(1, 8):
            parts = self.post(api, request(step))
            previous = range(max(1, step - 3), step)
            self.assertEqual(parts[1:-2:2], [dict(type="text", text=f"Historical step {k}") for k in previous])
            self.assertEqual(parts[2:-2:2], [client._image(request(k)["jpeg"]) for k in previous])
            self.assertNotIn("memory", json.loads(parts[0]["text"]))
        self.assertEqual(len(self.post(api, request(1))), 3)

    def test_semantic_keyframes_note_and_stop(self):
        api = client.ChatClient(LOOPBACK, memory="semantic")
        for step in range(1, 12):
            act = "left" if step == 5 else "stop" if step == 11 else "forward"
            parts = self.post(api, request(step, "left" if step == 6 else "forward"),
                              act, memory=f"地标 {step}")
            self.assertEqual(json.loads(parts[0]["text"])["memory"],
                             f"地标 {step-1}" if step > 1 else "")
            if step == 10:
                self.assertEqual(parts[2::2], [client._image(request(k)["jpeg"]) for k in (5, 8, 9, 10)])
        self.assertFalse(api._memory.frames)
        self.assertFalse(api._memory.note)
        fresh = self.post(api, request(1), memory="Start")
        self.assertEqual(json.loads(fresh[0]["text"])["memory"], "")
        self.assertEqual(len(fresh), 3)

    def test_invalid_notes_do_not_advance(self):
        api = client.ChatClient(LOOPBACK, memory="semantic")
        self.post(api, request(1), memory="At the tower")
        for extras in ({}, {"memory": " "}, {"memory": "a\nb"}, {"memory": None},
                       {"memory": ["a"]}, {"memory": "x"*257}, {"memory": "ok", "extra": 1}):
            with self.assertRaises(ValueError):
                self.post(api, request(2), **extras)
        self.response.read.return_value = answer('{"action":"stop","ticks":0,"memory":"a","memory":"b"}')
        with self.assertRaises(ValueError):
            api.exchange(request(2))
        parts = self.post(api, request(2), memory="x"*256)
        self.assertEqual(json.loads(parts[0]["text"])["memory"], "At the tower")
        self.assertEqual(len(parts), 5)
        for mode in ("visual", "none"):
            with self.assertRaises(ValueError):
                self.post(client.ChatClient(LOOPBACK, memory=mode), request(1), memory="invalid")

    def test_discontinuous_sequences_rejected_before_network(self):
        api = client.ChatClient(LOOPBACK, memory="visual")
        with self.assertRaises(ValueError):
            api.exchange(request(2))
        self.post(api, request(1))
        for bad in (request(3), request(2, "right"), dict(request(2), model="other"),
                    dict(request(2), instruction="New route")):
            with self.assertRaises(ValueError):
                api.exchange(bad)
        self.assertEqual(self.conn.request.call_count, 1)

    def test_flags(self):
        flags = ["--model", "m", "--episode", "e", "--out", "outputs"]
        self.assertEqual(server.parse_args(flags, direct=True).memory, "none")
        args = server.parse_args(flags + ["--memory", "visual", "--route-width-blocks", "2.5"], direct=True)
        self.assertEqual((args.memory, args.route_width_blocks), ("visual", 2.5))
        for opts in (["--memory", "bad"], ["--route-width-blocks", "-1"],
                     ["--route-width-blocks", "inf"], ["--memory", "semantic", "--mock"]):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                server.parse_args(flags + opts, direct=True)


if __name__ == "__main__":
    unittest.main()
