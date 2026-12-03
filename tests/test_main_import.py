"""Smoke tests for importing the runtime bot module."""


def test_main_module_imports_without_name_errors():
    import bot.main  # noqa: F401
