"""Task and asset identities for the pinned official MiniWoB HTML."""

from dataclasses import dataclass

MINIWOB_REVISION = "7fd85d71a4b60325c6585396ec4f48377d049838"
BROWSERGYM_VERSION = "0.14.2"
PLAYWRIGHT_VERSION = "1.44.0"

COMMON_ASSETS = {
    "common/ui_utils.js": "65301ee11f483df7e9114f3fac2e2938e8b56933fecbed36bce310e2d8d90368",
    "core/core.css": "795f8e686125b71e89a21ffe9e03406c6498f1e135175ba63321f3051a720042",
    "core/core.js": "db8f489ab947a3194b99e718bce5e59ea9aaf0a3c35410d8c9c79e56e6123d14",
    "core/d3.v3.min.js": "8ca4da6691fb142cd76283014e887e7c3e61e3b63eff9ebb08eeb5c51d56aafb",
}
WIDGET_ASSETS = {
    "core/jquery-ui/external/jquery/jquery.js": "430f36f9b5f21aae8cc9dca6a81c4d3d84da5175eaedcf2fdc2c226302cb3575",
    "core/jquery-ui/jquery-ui.min.css": "ac1c8f94750b39b12327a5d0c56fdf946dabfb6d91e5d2a202879ff9a5d67e29",
    "core/jquery-ui/jquery-ui.min.js": "28ce75d953678c4942df47a11707a15e3c756021cf89090e3e6aa7ad6b6971c3",
}


@dataclass(frozen=True)
class _TaskSpec:
    class_name: str
    digest: str
    actions: tuple[str, ...]
    labels: str | None = None
    checks: str | None = None
    field: str | None = None
    widget_assets: bool = False


TASKS = {
    "click-button": _TaskSpec(
        "ClickButtonTask",
        "54568526a8cfb37c2fc90fc09e41d4186065f955d4ee68ec58bbe39b005ac5b3",
        ("click",),
        labels="#area button",
    ),
    "click-button-sequence": _TaskSpec(
        "ClickButtonSequenceTask",
        "6e47da84af1abd96b52866b3547725f9256d89ae5a349230858a59fb70cb2d06",
        ("click",),
        labels="#area button",
    ),
    "click-checkboxes": _TaskSpec(
        "ClickCheckboxesTask",
        "b799bd1749dd603029e7479c56efceb38a425af47c04267fe46f6d7a64ac1895",
        ("check", "uncheck", "submit"),
        labels="#boxes label",
        checks="#boxes input[type=checkbox]",
        widget_assets=True,
    ),
    "click-link": _TaskSpec(
        "ClickLinkTask",
        "dc73e507c54a4be03b0c3b64fc6c02ea58ec845b17b000532f2f4782e7c7d729",
        ("click",),
        labels="#area .alink",
    ),
    "click-option": _TaskSpec(
        "ClickOptionTask",
        "b918237b51a1b364d990714deffbec9942dc8c1fac0920dce06adb2c07c5da6e",
        ("check", "submit"),
        labels="#boxes label",
        checks="#boxes input[type=radio]",
        widget_assets=True,
    ),
    "enter-text": _TaskSpec(
        "EnterTextTask",
        "cea0bd69c5070d069552879007c935fe6d715a05642127fa465b87f7e4bcaf05",
        ("fill", "submit"),
        field="#tt",
        widget_assets=True,
    ),
}
