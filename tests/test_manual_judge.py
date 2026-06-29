import copy
import unittest
from unittest import mock

import server


class ManualJudgePriorityTest(unittest.TestCase):
    def setUp(self):
        self._original_state = copy.deepcopy(server.game_state)
        self.admin_client = server.socketio.test_client(server.app)
        self.admin_client.emit("login", {
            "student_id": server.ADMIN_ID,
            "password": "admin-pass",
        })

    def tearDown(self):
        server.game_state.clear()
        server.game_state.update(self._original_state)
        self.admin_client.disconnect()

    def test_manual_wrong_before_answer_mode_keeps_next_choice_options_available(self):
        first = {
            "student_id": "S001",
            "name": "First",
            "nickname": "",
            "reaction_time_ms": 100,
        }
        second = {
            "student_id": "S002",
            "name": "Second",
            "nickname": "",
            "reaction_time_ms": 200,
        }
        server.game_state.update({
            "round_state": "judging",
            "responses": [first, second],
            "current_responder_index": 0,
            "current_question": {
                "id": "q1",
                "number": "1",
                "type": "choice",
                "prompt": "Pick one",
                "options": [
                    {"key": "A", "text": "Alpha"},
                    {"key": "B", "text": "Beta"},
                ],
                "answer": "A",
                "hint": "Hint should stay hidden",
            },
            "question_revealed": True,
            "question_hint_revealed": False,
            "question_score": 5,
            "question_attempts": [],
            "answer_mode": None,
            "first_responder_id": first["student_id"],
            "blank_live_answer": "",
        })

        self.admin_client.emit("judge", {"correct": False})

        self.assertEqual(server.game_state["round_state"], "judging")
        self.assertEqual(server.game_state["current_responder_index"], 1)
        self.assertEqual(server.game_state["answer_mode"], "choice")
        self.assertFalse(server.game_state["question_hint_revealed"])
        self.assertEqual(server.game_state["question_score"], 5)
        self.assertEqual(
            server.game_state["question_attempts"][0]["student_id"],
            first["student_id"],
        )

    def test_manual_correct_adds_score_and_returns_to_idle(self):
        responder = {
            "student_id": "S001",
            "name": "First",
            "nickname": "",
            "reaction_time_ms": 100,
        }
        server.game_state.update({
            "round_state": "judging",
            "round_number": 7,
            "responses": [responder],
            "current_responder_index": 0,
            "total_scores": {responder["student_id"]: 0},
            "current_question": None,
            "question_revealed": False,
            "question_score": 5,
            "question_attempts": [],
            "answer_mode": None,
            "first_responder_id": responder["student_id"],
            "blank_live_answer": "",
        })

        self.admin_client.emit("judge", {"correct": True})

        self.assertEqual(server.game_state["round_state"], "idle")
        self.assertEqual(server.game_state["total_scores"][responder["student_id"]], 5)
        self.assertEqual(server.game_state["round_history"][-1]["scorer_id"], responder["student_id"])


class EarlyBuzzDisqualificationTest(unittest.TestCase):
    def setUp(self):
        self._original_state = copy.deepcopy(server.game_state)
        self.client = server.socketio.test_client(server.app)
        self.client.emit("login", {
            "student_id": "S003",
            "password": "student-pass",
        })
        self.client.get_received()

    def tearDown(self):
        server.game_state.clear()
        server.game_state.update(self._original_state)
        self.client.disconnect()

    def test_reaction_click_during_waiting_disqualifies_student_for_round(self):
        server.game_state.update({
            "round_state": "waiting",
            "mode": "reaction",
            "responses": [],
            "round_start_time": None,
            "disqualified_students": set(),
        })

        self.client.emit("buzz", {})
        received = self.client.get_received()

        self.assertIn("S003", server.game_state["disqualified_students"])
        self.assertTrue(any(packet["name"] == "buzz_disqualified" for packet in received))

        server.game_state.update({
            "round_state": "active",
            "round_start_time": 1000,
        })
        self.client.emit("buzz", {"client_reaction_ms": 120})

        self.assertEqual(server.game_state["responses"], [])

    def test_clicker_mode_ignores_reaction_disqualification_flag(self):
        server.game_state.update({
            "round_state": "active",
            "mode": "clicker",
            "responses": [],
            "round_start_time": 1000,
            "disqualified_students": {"S003"},
            "click_counts": {},
        })

        self.client.emit("buzz", {})
        received = self.client.get_received()

        self.assertEqual(server.game_state["click_counts"]["S003"], 1)
        self.assertTrue(any(packet["name"] == "click_count" for packet in received))


class RoundStartBroadcastTest(unittest.TestCase):
    def setUp(self):
        self._original_state = copy.deepcopy(server.game_state)
        self.admin_client = server.socketio.test_client(server.app)
        self.admin_client.emit("login", {
            "student_id": server.ADMIN_ID,
            "password": "admin-pass",
        })
        self.admin_client.get_received()

    def tearDown(self):
        server.game_state.clear()
        server.game_state.update(self._original_state)
        self.admin_client.disconnect()

    def test_start_round_immediately_broadcasts_waiting_state(self):
        with mock.patch("server.eventlet.spawn"):
            self.admin_client.emit("start_round", {"mode": "reaction"})

        received = self.admin_client.get_received()
        full_states = [
            packet["args"][0]
            for packet in received
            if packet["name"] == "full_state"
        ]

        self.assertTrue(full_states)
        self.assertEqual(full_states[-1]["round_state"], "waiting")
        self.assertEqual(full_states[-1]["mode"], "reaction")


class LoginPasswordProtectionTest(unittest.TestCase):
    def setUp(self):
        self._original_state = copy.deepcopy(server.game_state)
        self.first_client = server.socketio.test_client(server.app)
        self.second_client = server.socketio.test_client(server.app)

    def tearDown(self):
        server.game_state.clear()
        server.game_state.update(self._original_state)
        self.first_client.disconnect()
        self.second_client.disconnect()

    def test_duplicate_login_requires_original_password_before_kicking_old_session(self):
        student_id = "S003"

        self.first_client.emit("login", {
            "student_id": student_id,
            "password": "class-pass",
        })
        self.first_client.get_received()
        self.assertEqual(len(server.game_state["connected_users"]), 1)

        self.second_client.emit("login", {
            "student_id": student_id,
            "password": "wrong-pass",
        })
        second_received = self.second_client.get_received()

        self.assertEqual(len(server.game_state["connected_users"]), 1)
        self.assertTrue(any(packet["name"] == "login_error" for packet in second_received))
        self.assertFalse(any(packet["name"] == "kicked" for packet in self.first_client.get_received()))

        self.second_client.emit("login", {
            "student_id": student_id,
            "password": "class-pass",
        })
        second_received = self.second_client.get_received()
        first_received = self.first_client.get_received()

        self.assertTrue(any(packet["name"] == "login_success" for packet in second_received))
        self.assertTrue(any(packet["name"] == "kicked" for packet in first_received))
        self.assertEqual(len(server.game_state["connected_users"]), 1)


if __name__ == "__main__":
    unittest.main()
