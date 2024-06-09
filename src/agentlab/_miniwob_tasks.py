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
WIDGET_HACKS = {
    "core/jquery-ui-hacks.js": "42ad1a94c796b11cf1556ae57a9cf705b74135bdc50807908da6ba0aa8e03610"
}
SHAPE_ASSETS = {
    "common/shapes.js": "0160839b9695cef26de53625170a3f4a01dbb6a474ec8fb81a4d6b058dc0d7c0",
}
TREE_ASSETS = {
    "core/jquery-ui/external/jquery/jquery.js": WIDGET_ASSETS[
        "core/jquery-ui/external/jquery/jquery.js"
    ],
    "common/special/navigate-tree/jquery.treeview.css": "28dd4703ae60962dd3480e7a37a9ca4b432b33baa14dbfc3b202accc04942cec",
    "common/special/navigate-tree/jquery.treeview.min.js": "b2254d2d32275f5993020eccbf8c4a216446af5cbc4249f104c0cdb2ae4a9cb3",
    "common/special/navigate-tree/images/file.gif": "73173da9b90c8a89a390878c437e293c1046b05be4218e845c5914d50a06de24",
    "common/special/navigate-tree/images/folder.gif": "dd387c11742e0ff12f4fd19dbe2915eb67a9bbb426359573f4b070d78b577894",
    "common/special/navigate-tree/images/folder-closed.gif": "42293492f245e078452625420435b56277b8b05e86382c27cf76826b1fadd97d",
    "common/special/navigate-tree/images/treeview-default.gif": "3a2019b92f90c4595c2272f1e6f3a0de62bf67943448354da427819ff4f755d1",
    "common/special/navigate-tree/images/treeview-default-line.gif": "0125011b7c87fd0eddaf5a8b8fd1dcd095442995124f04105a86761f292b4388",
}
WIDGET_ICONS = {
    "core/jquery-ui/images/ui-icons_444444_256x240.png": "eaf7c7ee2747275dda6c53e731a10db1a7b15f4fbb46e1b69d6bb2056bc9fd81",
    "core/jquery-ui/images/ui-icons_555555_256x240.png": "5d04051dfd9d2d740355404f98a683d1ec0feb2fca7d76e533c1a6e5ce92dd2e",
    "core/jquery-ui/images/ui-icons_777620_256x240.png": "9dbe4a0d03feed6f65eb2560a0a8b4ba4264545ee8fd31c1763a3b219d0328d6",
    "core/jquery-ui/images/ui-icons_777777_256x240.png": "e75b27211e16fcf94715168001bb7055ca376d46f928110ba3d0825232452e5a",
    "core/jquery-ui/images/ui-icons_cc0000_256x240.png": "02891575d4358e9edde3e42d94057f8e9f82a9d64376f71ee86cef149d30537e",
    "core/jquery-ui/images/ui-icons_ffffff_256x240.png": "b6b06deef2b924cc3835d63f4883d47882734a33e71b212d917a68cede3b8e9d",
}
SCENE_ASSETS = {"shapes": SHAPE_ASSETS, "tree": TREE_ASSETS, "widget-icons": WIDGET_ICONS}
SHAPE_NODES = "#area_svg > :is(circle, rect, polygon, text)"


@dataclass(frozen=True)
class _TaskSpec:
    class_name: str
    digest: str
    actions: tuple[str, ...]
    labels: str | None = None
    checks: str | None = None
    field: str | None = None
    submit: str = "#subbtn"
    widget_assets: bool = False
    widget_hacks: bool = False
    navigation_labels: tuple[str, ...] = ()
    fixed_labels: tuple[str, ...] = ()
    label_can_disappear: bool = False
    multi_select: str | None = None
    context: str | None = None
    context_size: int | tuple[int, int] = 0
    context_mode: str = "text"
    label_mode: str = "text"
    fields: str | None = None
    selected_buttons: bool = False
    scene_assets: str | None = None
    label_attribute: str | None = None
    pointer: str | None = None
    directions: tuple[str, ...] = ()


TASKS = {
    "choose-list": _TaskSpec(
        "ChooseListTask",
        "ecf216009d4a0dda4d8beab574d03c2919ee6d44f7b9c6e850e26f3d8abe9586",
        ("select", "submit"),
        labels="#options option",
        field="#options",
        submit="#area button",
    ),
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
    "click-collapsible-2-nodelay": _TaskSpec(
        "ClickCollapsible2NodelayTask",
        "ca2bc054b140e3570f88d74d0e212cd7bb7543d59727011566f03b1829a937ad",
        ("click",),
        labels="#area h3, #area .alink:visible",
        widget_assets=True,
        widget_hacks=True,
        navigation_labels=("Section #1", "Section #2", "Section #3"),
    ),
    "click-dialog": _TaskSpec(
        "ClickDialogTask",
        "a6ba34b2e359f898f56cf69fb8c7b0c7c5ae94f7eaa0dfd36d9adb94121720f3",
        ("click",),
        labels=".ui-dialog-titlebar-close:visible",
        fixed_labels=("Close",),
        label_can_disappear=True,
        widget_assets=True,
        widget_hacks=True,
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
    "click-scroll-list": _TaskSpec(
        "ClickScrollListTask",
        "f935c0aff5bd95887a690510eadeea18cf8857d8708475bfbf17f57d8bec9baf",
        ("select-many", "submit"),
        labels="#options option",
        multi_select="#options",
        submit="#area button",
    ),
    "click-tab-2": _TaskSpec(
        "ClickTab2Task",
        "ef8e2e6c354889fb5269f4d25517331c696b15bc798a42d11f7678301d4f4399",
        ("click",),
        labels="#area .ui-tabs-anchor, #area .alink:visible",
        widget_assets=True,
        widget_hacks=True,
        navigation_labels=("Tab #1", "Tab #2", "Tab #3"),
    ),
    "drag-items": _TaskSpec(
        "DragItemsTask",
        "8e8245c6ac63eb1bd96d4dce67e62c3d37acd6ddac7219ba4ebb11dc4eab5d95",
        ("reorder",),
        labels="#sortable li > div",
        widget_assets=True,
        widget_hacks=True,
    ),
    "drag-sort-numbers": _TaskSpec(
        "DragSortNumbersTask",
        "3dc76a6cd1bbc76c4ce54f2da50bdb5cada4b233aaa85381c755d5977d08f11d",
        ("reorder", "submit"),
        labels="#sortable li > div",
        widget_assets=True,
    ),
    "enter-text": _TaskSpec(
        "EnterTextTask",
        "cea0bd69c5070d069552879007c935fe6d715a05642127fa465b87f7e4bcaf05",
        ("fill", "submit"),
        field="#tt",
        widget_assets=True,
    ),
    "enter-text-dynamic": _TaskSpec(
        "EnterTextDynamicTask",
        "eed2d8aa9da773f4c20342a80ec9f3b022c11bdd2d48b74721b31ae80f2e013f",
        ("fill", "submit"),
        field="#tt",
    ),
    "enter-time": _TaskSpec(
        "EnterTimeTask",
        "4d4b7eb8fdd1f928d744015daaaf77fec2893225e1bfcb568c16e86e446f611b",
        ("fill", "submit"),
        field="#tt",
    ),
    "focus-text": _TaskSpec(
        "FocusTextTask",
        "90aa824a79798f11297821997045254d72bcb661b814b139e730e0776efd517e",
        ("focus",),
        labels="#area input",
        fixed_labels=("Textbox",),
    ),
    "focus-text-2": _TaskSpec(
        "FocusText2Task",
        "8e06d4608afbbad3e1ac2ca2b05e6dfcba1368cdbb1de7dfdf44ccaf1f6eab47",
        ("focus",),
        labels="#area input",
        fixed_labels=("1st", "2nd", "3rd"),
    ),
    "read-table": _TaskSpec(
        "ReadTableTask",
        "f6367d296342c7302f2fe303f0111b1b10104cea6a201f2fe545462f2ee4dd84",
        ("fill", "submit"),
        field="#tt",
        context="#tab td:visible",
        context_size=10,
    ),
    "simple-arithmetic": _TaskSpec(
        "SimpleArithmeticTask",
        "aaec2577df9838ea8301820dfbecf257e87f7a9cdf88cfc9e5787200d8294561",
        ("fill", "submit"),
        field="#math-answer",
        context="#math-problem:visible",
        context_size=1,
    ),
    "use-slider": _TaskSpec(
        "UseSliderTask",
        "f963ae65bdfe4e05684f2baef71215f154e93e642afadd3cd83c62e5a4dfbb8f",
        ("adjust", "submit"),
        labels="#slider .ui-slider-handle",
        fixed_labels=("Slider 1",),
        context="#val",
        context_size=1,
        widget_assets=True,
    ),
    "use-slider-2": _TaskSpec(
        "UseSlider2Task",
        "85537824f72f1b347f85bb520c524d622c2d9de54626fd8faebf5311087c67f4",
        ("adjust", "submit"),
        labels="#area .ui-slider-handle",
        fixed_labels=("Slider 1", "Slider 2", "Slider 3"),
        context="#val-1, #val-2, #val-3",
        context_size=3,
        widget_assets=True,
    ),
    "use-spinner": _TaskSpec(
        "UseSpinnerTask",
        "7a8f15f34c67d13b108050985af04be16ffb09755736c15a4571564432c1f485",
        ("click", "submit"),
        labels="#area .ui-spinner-button",
        fixed_labels=("Increase", "Decrease"),
        field="#spinner",
        widget_assets=True,
    ),
    "click-collapsible-nodelay": _TaskSpec(
        "ClickCollapsibleNodelayTask",
        "f871063cf339527f28df47fc328488481ca4627f426c6580084a30732e4d3efc",
        ("click", "submit"),
        labels="#area h3",
        context="#area h3",
        context_mode="expanded",
        context_size=1,
        widget_assets=True,
        widget_hacks=True,
    ),
    "click-shape": _TaskSpec(
        "ClickShapeTask",
        "4ccabc5803e4d06600e9d24a32027d18785c5c81881b47af9b8981e7cdf4f058",
        ("click",),
        labels=SHAPE_NODES,
        label_mode="shapes",
        context=SHAPE_NODES,
        context_mode="shapes",
        context_size=(3, 19),
        scene_assets="shapes",
    ),
    "click-tab": _TaskSpec(
        "ClickTabTask",
        "d47a0e3ebb7804d4a3f3712424493dd3b61782f2e5e244e0569cc2b00409e5b3",
        ("click",),
        labels="#area .ui-tabs-anchor",
        widget_assets=True,
        widget_hacks=True,
    ),
    "click-tab-2-hard": _TaskSpec(
        "ClickTab2HardTask",
        "d24fccfc4f856b9cc57d1ae216645d70f0df0bb18d2f4495cbc85d33e40766ba",
        ("click",),
        labels="#area .ui-tabs-anchor, #area .alink:visible",
        widget_assets=True,
        widget_hacks=True,
    ),
    "count-shape": _TaskSpec(
        "CountShapeTask",
        "49781534a3f1cdb34090c607987add8053f556934362cd3855da37cc8c3f0bf2",
        ("click",),
        labels="#count-buttons button",
        context=SHAPE_NODES,
        context_mode="shapes",
        context_size=(3, 9),
        scene_assets="shapes",
    ),
    "enter-text-2": _TaskSpec(
        "EnterText2Task",
        "eb1ba64e22267689c82f10561e4a8e839c0ad134266f2f95efcc939f4e01e4fc",
        ("fill", "submit"),
        field="#tt",
    ),
    "find-word": _TaskSpec(
        "FindWordTask",
        "1e8b18d2efec5dc71f3da9e46f73bea83000f85664e818f707d562d8defccad7",
        ("fill", "submit"),
        field="#answer-input",
        context="#area p",
        context_size=1,
    ),
    "grid-coordinate": _TaskSpec(
        "GridCoordinateTask",
        "a2233d74dbefa8667256989c8344b82cb4fc971baf1e7d965e0259f9d2e35020",
        ("click",),
        labels="#area circle.plot-point",
        label_mode="id",
        scene_assets="shapes",
    ),
    "identify-shape": _TaskSpec(
        "IdentifyShapeTask",
        "70f38bf958a0c5a8628212d3c4d8ad0dedc29b94be0fb694e213e2fcaa47862f",
        ("click",),
        labels="#area-buttons button",
        context=SHAPE_NODES,
        context_mode="shapes",
        context_size=1,
        scene_assets="shapes",
    ),
    "navigate-tree": _TaskSpec(
        "NavigateTreeTask",
        "80a9d4869a08981396fd6f8cde7d313df86e4f29d206b606e0dd6e910a95ce0f",
        ("click",),
        labels="#tree .expandable-hitarea:visible, #tree li > span:visible",
        label_mode="tree",
        scene_assets="tree",
    ),
    "odd-or-even": _TaskSpec(
        "OddOrEvenTask",
        "5a7c911fd323e6c890077df7652963fedce008e95fa08c4e62b4987da18dcbd4",
        ("click", "submit"),
        labels="#numbers button",
        fixed_labels=(
            "Row 1 Odd",
            "Row 1 Even",
            "Row 2 Odd",
            "Row 2 Even",
            "Row 3 Odd",
            "Row 3 Even",
        ),
        selected_buttons=True,
        submit="#submit",
        context="#numbers .display-number",
        context_size=3,
        widget_assets=True,
    ),
    "read-table-2": _TaskSpec(
        "ReadTable2Task",
        "a0fdd070c5fda16e644b7962d5c3fe9553bd6ac1421edc8fd9e2b74f237430f3",
        ("fill-field", "submit"),
        labels="#form label",
        fields="#form input",
        context="#tab td:visible",
        context_size=10,
    ),
    "scroll-text": _TaskSpec(
        "ScrollTextTask",
        "1eb033b54a45951ad038b20fdc9486dd672e5160f110c51fac5f310b42ac4b32",
        ("fill", "submit"),
        field="#answer-input",
        context="#text-area",
        context_mode="value",
        context_size=1,
    ),
    "simple-algebra": _TaskSpec(
        "SimpleAlgebraTask",
        "5d0f0ab01c7a187da03531f54908d5ed5e51dedaf95fcd88ea37efab9878ee1b",
        ("fill", "submit"),
        field="#math-answer",
        context="#math-problem",
        context_size=1,
    ),
    "unicode-test": _TaskSpec(
        "UnicodeTestTask",
        "60c5cd8675f9263a114d9ce71146465a0d9af21640d68e0c688d88699e4e347e",
        ("click",),
        labels="#area button",
    ),
    "choose-date-easy": _TaskSpec(
        "ChooseDateEasyTask",
        "99a65a9b8ec71d5b2c08a9f871e4075fe6f5bee09beebcdbc2ec45b732a49bca",
        ("click", "submit"),
        labels="#datepicker, #ui-datepicker-div:visible .ui-datepicker-calendar a",
        label_mode="calendar",
        field="#datepicker",
        widget_assets=True,
        scene_assets="widget-icons",
    ),
    "circle-center": _TaskSpec(
        "CircleCenterTask",
        "2582b004c5f65cc491f1eafd9e0af91482373aba0205790015c773e1c2426743",
        ("mark", "submit"),
        context="#svg-grid .black-circle, #svg-grid #blue-circle",
        context_mode="points",
        context_size=(1, 2),
        pointer="#svg-grid",
        scene_assets="shapes",
    ),
    "click-checkboxes-large": _TaskSpec(
        "ClickCheckboxesLargeTask",
        "f7a500a6466bfe8650f8090187c9f798857fc9d61cbd3be08c52931cfe756cba",
        ("check", "uncheck", "submit"),
        labels="#boxes-left label, #boxes-right label",
        checks="#boxes-left input[type=checkbox], #boxes-right input[type=checkbox]",
        widget_assets=True,
    ),
    "click-checkboxes-transfer": _TaskSpec(
        "ClickCheckboxesTransferTask",
        "1cd4ca8fc36f8080176c183f2a10910034708fcc9d7a56ce88615eaefb0db753",
        ("check", "uncheck", "submit"),
        labels="#boxes label",
        checks="#boxes input[type=checkbox]",
        widget_assets=True,
    ),
    "click-color": _TaskSpec(
        "ClickColorTask",
        "1a272583b674874291320183f9a62137d26caae489cfcb88edd9d7286ab0f066",
        ("click",),
        labels="#area .color",
        label_attribute="data-color",
    ),
    "click-dialog-2": _TaskSpec(
        "ClickDialog2Task",
        "dc469c5e7085af357f3ebea68b9b5338556c9bd98890bff43ce9086484c176c1",
        ("click",),
        labels=".ui-dialog button:visible",
        fixed_labels=("x", "Cancel", "OK"),
        label_can_disappear=True,
        widget_assets=True,
        widget_hacks=True,
        scene_assets="widget-icons",
    ),
    "click-shades": _TaskSpec(
        "ClickShadesTask",
        "3ac288fafe383ac0bd418ba5dc41fb0c20885c6dd62246a9b3017941212657bf",
        ("click", "submit"),
        labels="#area > span",
        label_mode="shades",
        context="#area > span",
        context_mode="shades",
        context_size=12,
        selected_buttons=True,
        submit="#submit",
    ),
    "click-widget": _TaskSpec(
        "ClickWidgetTask",
        "8113cc805d4465581ced1d3acc3d6315e3ea0249b3c6b9d7674b8d1b692a4a44",
        ("click",),
        labels="#area .widget [data-type]",
        label_attribute="data-type",
        widget_assets=True,
    ),
    "drag-box": _TaskSpec(
        "DragBoxTask",
        "f53a8ee7981b1510fae060428bddedc140de915906f2b8830b64eeaa010a200b",
        ("drag", "submit"),
        context="#draggableSmall, #draggableLarge",
        context_mode="bounds",
        context_size=2,
        pointer="#draggableSmall",
        directions=("inside",),
        widget_assets=True,
    ),
    "drag-single-shape": _TaskSpec(
        "DragSingleShapeTask",
        "c542495a5153b00d8f3a0f619be9e10e121f0a2350944e0e1d5fecc068b1f4b3",
        ("drag", "submit"),
        context="#area .black-shape",
        context_mode="translation",
        context_size=1,
        pointer="#area .black-shape",
        directions=("left", "right", "up", "down"),
        scene_assets="shapes",
    ),
    "enter-date": _TaskSpec(
        "EnterDateTask",
        "30d9ed7f57bb33df2331b23307d1a10adc44f605da188061046e18900091eea9",
        ("fill", "submit"),
        field="#tt",
    ),
    "find-greatest": _TaskSpec(
        "FindGreatestTask",
        "087142af9245e4f9e641351e24da2e8e42ff7791a151354a434a9b573fc17686",
        ("click", "submit"),
        labels="#cardholder .card",
        fixed_labels=("Card 1", "Card 2", "Card 3"),
        context="#cardholder .card:not(.hidden)",
        context_mode="cards",
        context_size=(0, 1),
        submit="#submit",
    ),
    "find-midpoint": _TaskSpec(
        "FindMidpointTask",
        "893e546c15df25e42914acce31624cdf4b4655f635d2e0f266fd5c1b2a8b2cb3",
        ("mark", "submit"),
        context="#svg-grid .black-circle, #svg-grid #blue-circle",
        context_mode="points",
        context_size=(2, 3),
        pointer="#svg-grid",
        scene_assets="shapes",
    ),
    "guess-number": _TaskSpec(
        "GuessNumberTask",
        "feb3c36729b8971af52a2bb541521951b62f91cf67c326ac58131d13ab4b6f25",
        ("fill", "submit"),
        field="#tt",
        context="#feedback > div:visible",
        context_size=(0, 1),
        widget_assets=True,
    ),
    "resize-textarea": _TaskSpec(
        "ResizeTextareaTask",
        "6f57d27eb771f05332b2ff33b5355d2c1d0931d6a91506cacdc2ee33bf66ee17",
        ("resize", "submit"),
        context="#tt",
        context_mode="bounds",
        context_size=1,
        pointer="#area .ui-resizable-se",
        submit="#submit",
        widget_assets=True,
        scene_assets="widget-icons",
    ),
    "scroll-text-2": _TaskSpec(
        "ScrollText2Task",
        "d33eb413e9c9070ea84bd4ae1206dd2a13fedccdc4ee188c2f1d1e752ba55515",
        ("scroll-edge", "submit"),
        context="#text-area",
        context_mode="scroll",
        context_size=1,
        pointer="#text-area",
    ),
    "use-autocomplete-nodelay": _TaskSpec(
        "UseAutocompleteNodelayTask",
        "3cdd46751c981fd3a3612d903752fcb2c33df2d378426658ebbcdce12979a99b",
        ("fill", "click", "submit"),
        labels=".ui-autocomplete li:visible",
        label_can_disappear=True,
        field="#tags",
        widget_assets=True,
    ),
}
