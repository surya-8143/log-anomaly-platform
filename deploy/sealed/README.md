# The server's passwords, encrypted

`task server:seal` writes them here, one file for each release that has any ([ADR 0100](../../docs/adr/0100-sealed-secrets.md), [guide](../../docs/oracle.md)). Only the server can read them. Argo CD gives them to the server, which turns each into a Secret.

Until there is a server, there is nothing here.
