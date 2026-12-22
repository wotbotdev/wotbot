import unittest

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from wotbot.agent_api.runtime import final_reply_text


class FinalReplyTextTestCase(unittest.TestCase):
    def test_returns_answer_after_tool_result(self) -> None:
        messages = [
            HumanMessage(id="user", content="create a nice little plot"),
            AIMessage(
                id="call", content="", tool_calls=[{"id": "t1", "name": "run_code", "args": {}}]
            ),
            ToolMessage(id="tool", tool_call_id="t1", content="{}"),
            AIMessage(id="answer", content="Here is the plot of day-ahead prices."),
        ]

        self.assertEqual(final_reply_text(messages, set()), "Here is the plot of day-ahead prices.")

    def test_returns_latest_answer(self) -> None:
        messages = [
            HumanMessage(id="user", content="list my things"),
            AIMessage(id="answer", content="There is 1 Thing available."),
        ]

        self.assertEqual(final_reply_text(messages, set()), "There is 1 Thing available.")

    def test_ignores_messages_already_seen(self) -> None:
        messages = [
            AIMessage(id="old", content="Previous turn answer."),
            AIMessage(id="new", content="This turn answer."),
        ]

        self.assertEqual(final_reply_text(messages, {"new"}), "Previous turn answer.")

    def test_does_not_publish_a_tool_call_as_an_answer(self) -> None:
        call = AIMessage(content="Reading", tool_calls=[{"id": "t1", "name": "read", "args": {}}])
        self.assertEqual(final_reply_text([call], set()), "")


if __name__ == "__main__":
    unittest.main()
