# Swagger UI

`/docs` shows `/openapi.json` with these files. They come unchanged from the
npm package `swagger-ui-dist` 5.36.0 (Apache-2.0, see `LICENSE` and `NOTICE`;
the libraries in the bundle are listed in `swagger-ui-bundle.js.LICENSE.txt`).

- Package: <https://registry.npmjs.org/swagger-ui-dist/-/swagger-ui-dist-5.36.0.tgz>
- Its npm integrity: `sha512-Lt6/Kb0gXmLdiabLhvso4VdJP9V7qJWB0zh0gzeXUV3+CMOTzMmvpJRSXN7EAjfwixwmoi9ezDbLHiexC7lA9A==`

To update, copy the same five files from a newer package, change this page and
run `uv run --group e2e python -m e2e.docs_smoke`. The script that starts
Swagger UI is ours: `web/static/js/docs.js`.
