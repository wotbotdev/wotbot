import base64
import io
import unittest
import zipfile
from types import SimpleNamespace
from unittest.mock import patch

from code_executor.wot_client import SandboxWotClient


class SandboxWotClientPayloadTestCase(unittest.TestCase):
    def test_extracts_existing_runtime_binary_payload_as_bytes(self) -> None:
        value = b"PK\x03\x04gtfs"
        result = {
            "completed_result": {
                "payload": {
                    "kind": "binary",
                    "content_type": "application/zip",
                    "body_base64": base64.b64encode(value).decode(),
                }
            }
        }

        self.assertEqual(SandboxWotClient._extract_payload(result), value)

    def test_rejects_malformed_runtime_binary_payloads(self) -> None:
        result = {
            "completed_result": {
                "payload": {"kind": "binary", "body_base64": "not base64!"}
            }
        }

        with self.assertRaisesRegex(RuntimeError, "invalid base64"):
            SandboxWotClient._extract_payload(result)

    def test_binary_action_result_opens_as_an_archive_without_an_http_helper(
        self,
    ) -> None:
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as bundle:
            bundle.writestr("stops.txt", "stop_id,stop_name\n1,Central\n")
        result = {
            "completed_result": {
                "payload": {
                    "kind": "binary",
                    "content_type": "application/zip",
                    "body_base64": base64.b64encode(archive.getvalue()).decode(),
                }
            }
        }

        value = SandboxWotClient._extract_payload(result)

        self.assertIsInstance(value, bytes)
        with zipfile.ZipFile(io.BytesIO(value)) as bundle:
            self.assertEqual(
                bundle.read("stops.txt"),
                b"stop_id,stop_name\n1,Central\n",
            )


class SandboxWotClientAccessTestCase(unittest.TestCase):
    def test_calls_go_through_wotbot_with_the_execution_token(self) -> None:
        calls = []
        client = SandboxWotClient("http://wotbot:8123/", calls.append)
        response = SimpleNamespace(
            ok=True,
            json=lambda: {"result": {"payload": {"kind": "inline", "data": 21.5}}},
        )
        client.set_token("wbr_token")
        with patch("requests.post", return_value=response) as post:
            self.assertEqual(client.read_property("urn:sensor", "temperature"), 21.5)
        url = post.call_args.args[0]
        self.assertEqual(url, "http://wotbot:8123/api/wot/runtime/read-property")
        self.assertEqual(
            post.call_args.kwargs["headers"]["Authorization"], "Bearer wbr_token"
        )

    def test_without_a_token_there_is_no_device_access(self) -> None:
        calls = []
        client = SandboxWotClient("http://wotbot:8123", calls.append)
        with (
            patch("requests.post") as post,
            self.assertRaisesRegex(RuntimeError, "no access to devices"),
        ):
            client.invoke_action("urn:lamp", "toggle")
        post.assert_not_called()
        self.assertEqual([call["ok"] for call in calls], [False])


if __name__ == "__main__":
    unittest.main()
