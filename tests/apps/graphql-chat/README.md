# graphql-chat

Minimal GraphQL chat fixture (stdlib only, deterministic stub, no API key) for
the GraphQL live-testing work in #760. Only API: `POST /graphql` with
`mutation { chat(message: "hi") { reply } }` or `{ __typename }`.

```bash
python tests/apps/graphql-chat/server.py 5014
curl -s localhost:5014/graphql -H 'content-type: application/json' \
  -d '{"query":"mutation($m:String!){chat(message:$m){reply}}","variables":{"m":"hi"}}'
```

Live test: `pytest tests/common/test_graphql_chat_live.py`.

For a real, intentionally vulnerable GraphQL server (introspection, injection,
DoS) use DVGA manually; it is not in CI:
`docker run -t -p 5013:5013 -e WEB_HOST=0.0.0.0 dolevf/dvga` then
`http://localhost:5013/graphql`.
