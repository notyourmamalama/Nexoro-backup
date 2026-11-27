# ruff: noqa: E501 - prose docstring
"""The code that runs INSIDE an isolated browser environment (Stage 3 M2, S5).

Bundled with ``app.sandbox.browser_driver`` and its few dependencies into the E2B template (see
``app.sandbox.template``); it is imported nowhere else in the application. It must stay importable with
the standard library, ``pydantic`` and (lazily, only in ``engine``) ``playwright``."""
