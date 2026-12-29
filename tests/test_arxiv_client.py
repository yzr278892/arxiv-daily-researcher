"""SDK integration checks, using synthetic transports and temporary state."""

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from utils.arxiv_client import ArxivTransportSession, create_local_transport, create_arxiv_transport


class ArxivClientTests(unittest.TestCase):
    def test_sdk_session_passes_request_proxies_to_shared_controller(self):
        controller = Mock()
        session = ArxivTransportSession(Path("unused"), controller=controller)
        session.proxies.update({"https": "http://proxy.invalid:8080"})
        result = session.get("https://export.arxiv.org/api/query?search_query=cat:quant-ph")
        self.assertIs(result, controller.get.return_value)
        self.assertEqual(controller.get.call_args.kwargs["proxies"], session.proxies)

    def test_local_factory_uses_shared_data_directory_and_source_proxy_scope(self):
        contact = "synthetic+arxiv@example.invalid"
        with tempfile.TemporaryDirectory() as directory, patch(
            "utils.arxiv_client.ArxivRequestController"
        ) as controller:
            settings = SimpleNamespace(
                DATA_DIR=Path(directory),
                ARXIV_CONTACT_EMAIL=contact,
                get_proxy_dict=Mock(return_value=None),
            )
            create_local_transport(settings)
            create_local_transport(settings)
        self.assertEqual(controller.call_args_list[0].args, controller.call_args_list[1].args)
        self.assertEqual(controller.call_args_list[0].args, (Path(directory),))
        self.assertEqual(controller.call_args.kwargs["contact_email"], contact)
        settings.get_proxy_dict.assert_called_with("arxiv")

    def test_remote_factory_never_constructs_a_local_upstream_client(self):
        settings = SimpleNamespace(DATA_DIR=Path("unused"), ARXIV_COLLECTOR_URL="https://collector.example.com", ARXIV_COLLECTOR_TOKEN="fixture-token-0123456789abcdef0123456789")
        settings.ARXIV_CONTACT_EMAIL = "synthetic+arxiv@example.invalid"
        with patch("utils.arxiv_collector.ArxivCollectorClient") as remote, patch(
            "utils.arxiv_client.create_local_transport"
        ) as local:
            result = create_arxiv_transport(settings)
        remote.assert_called_once_with(settings.ARXIV_COLLECTOR_URL, settings.ARXIV_COLLECTOR_TOKEN)
        local.assert_not_called()
        self.assertIs(result.controller, remote.return_value)

    def test_disabled_collector_uses_local_transport_with_saved_credentials(self):
        settings = SimpleNamespace(
            DATA_DIR=Path("unused"),
            ARXIV_COLLECTOR_ENABLED=False,
            ARXIV_COLLECTOR_URL="https://collector.example.com",
            ARXIV_COLLECTOR_TOKEN="fixture-token-0123456789abcdef0123456789",
        )
        proxies = {"https": "http://proxy.invalid:8080"}
        with patch("utils.arxiv_collector.ArxivCollectorClient") as remote, patch(
            "utils.arxiv_client.create_local_transport"
        ) as local:
            result = create_arxiv_transport(settings, proxy_dict=proxies)
        remote.assert_not_called()
        local.assert_called_once_with(settings, proxy_dict=proxies)
        self.assertIs(result, local.return_value)
