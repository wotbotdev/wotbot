# Discovery plugin wheels

Place trusted deployment wheels here **before** building the WoTBot image.
The build installs every wheel in this directory offline, including any
dependencies that are not already in the image. Wheels are ignored by Git.
Keep this directory free of old builds and unrelated packages.
See [External discovery](../../docs/integrations/discovery.md).
