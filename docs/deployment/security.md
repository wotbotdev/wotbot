# Security boundary

`wotbot` assumes an internal-service deployment model. Public traffic should terminate at `ui`, with `wotbot`, `code-executor`, `wot-runtime`, `virtual-servient`, `rdf-service`, Postgres, and Valkey kept off the public internet.

Shared internal credentials protect service-to-service calls when configured. Registry API keys are intended for registry management and search, not direct unrestricted device control.
