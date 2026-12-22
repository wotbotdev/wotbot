"""Offline provider doubles for core tests, independent of installed plugins."""

from wotbot.discovery.models import CandidateDraft, OnboardingResult, ProviderConfigSpec
from wotbot.discovery.providers.base import DiscoveryProvider, provider_thing_id


class ExampleProvider(DiscoveryProvider):
    name = "example"
    config = ProviderConfigSpec(fields=frozenset({"url"}), url_fields=("url",))

    async def search(self, source, intent, limit, *, public_http=None):
        return []

    async def onboarding_document(self, source, candidate, *, runtime):
        return OnboardingResult(
            document={
                "@context": "https://www.w3.org/2022/wot/td/v1.1",
                "id": provider_thing_id(self.name, source.id, candidate.external_id),
                "title": candidate.title,
                "securityDefinitions": {"nosec_sc": {"scheme": "nosec"}},
                "security": "nosec_sc",
            }
        )


class LookupProvider(ExampleProvider):
    name = "lookup"

    async def candidate(self, source, external_id, *, public_http=None):
        return CandidateDraft(
            provider=self.name,
            source_id=source.id,
            external_id=external_id,
            kind="dataset",
            title="Example",
        )

    async def invoke_api(self, *args, **kwargs):
        raise AssertionError("Unexpected provider operation")
