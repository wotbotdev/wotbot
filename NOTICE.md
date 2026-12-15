# WoTBot

Copyright (c) 2026 Deutsches Forschungszentrum für Künstliche Intelligenz GmbH (DFKI)

DFKI licenses its original work under the [MIT License](LICENSE).
Third-party material retains its own terms. Keep the
[third-party notices](THIRD_PARTY_NOTICES.md) and [license texts](licenses/)
with copies of the corresponding components. These credits also apply to
material present in WoTBot 0.2.2.

## Included and adapted material

- The catalog uses a local copy of the W3C Thing Description 1.1 validation
  schema and small selections of SOSA and QUDT terms. WoTBot stores the
  selected terms as JSON records with local categories and aliases.
- The panel validator uses Microsoft's Playwright seccomp profile with
  `chroot` added to the allowed system calls.
- The frontend includes adapted shadcn/ui components, Geist fonts and
  Kenney interface sounds.
