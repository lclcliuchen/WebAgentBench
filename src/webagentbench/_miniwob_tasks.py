"""Task and asset identities for the pinned official MiniWoB HTML."""

from dataclasses import dataclass

from ._miniwob_credentials import _LOGIN_LABELS, _PASSWORD_LABELS
from ._miniwob_flights import FLIGHT_CONTROLS
from ._miniwob_food import FOOD_CONTROLS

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
SCENE_ASSETS = {
    "shapes": SHAPE_ASSETS,
    "tree": TREE_ASSETS,
    "widget-icons": WIDGET_ICONS,
    "drawing": {
        "core/d3.v4.min.js": "e502d1e29bf595d2473b7cc9abaa300a3898240fdfff0b8029d93e1f5a0da2cb",
    },
    "color-picker": {
        "core/jscolor.min.js": "08959f50278fde32dd50c54d52597ac90c77ee087d00a9974d1c6f45fee3ceba",
    },
    "dropdown": {
        "common/special/dropdown/selectric.css": "aabc43c572699468e8b19b1116a641e64a7292146977f96e56937f0661e3069a",
        "common/special/dropdown/jquery.selectric.js": "a5ea7d59083ae327a804de07310cda8dcb97d03f4295733d63cfeec808d5fc3b",
    },
    "pie": {
        "common/special/click-pie/raphael.min.js": "0a02d6021c8cf2597497dfad2df84ef4f952dc049e7dff68fbd010f953fb46a6",
        "common/special/click-pie/raphael.icons.min.js": "51777d20fdcc55bc673839642611f675c61ab0e20ed7e256092edb3fc36146b2",
        "common/special/click-pie/wheelnav.min.js": "0d1ce8836d0e136fb064113ee7f71c0c6183a0c3cb61731532b8db964dd14912",
    },
    "game-board": {
        "core/jquery-ui/external/jquery/jquery.js": WIDGET_ASSETS[
            "core/jquery-ui/external/jquery/jquery.js"
        ],
        "common/special/tic-tac-toe/x.png": "379da923f1a933c5b9b7766791f5a30151c978afdffb59670ef5fbc5944195e8",
        "common/special/tic-tac-toe/o.png": "69cf28b082bcf4eeff65f9ceb4bc8600b6e2a7c6f8acdaceb30435b98137ec87",
    },
}
_JQUERY = "core/jquery-ui/external/jquery/jquery.js"
_PINNED_JQUERY = {_JQUERY: WIDGET_ASSETS[_JQUERY]}
_INBOX_ASSETS = {
    **_PINNED_JQUERY,
    "common/special/navigate-tree/jquery.treeview.min.js": TREE_ASSETS[
        "common/special/navigate-tree/jquery.treeview.min.js"
    ],
    **{
        f"common/special/email-inbox/{name}.png": digest
        for name, digest in {
            "delete": "8ad69e8d19c866e6dd5a6dfc33d7ffc2001dc2440b1168a69512cdbe89d62945",
            "forward": "d617e91fd8b0bfb5540aaec5d62f3040bc13198cfd5cc30d041430e296d91985",
            "left-arrow-white": "c02c687b2aabe57ab3c1359d5b96cd72bbb9905dc17a71bec6e7fb67b61428e3",
            "left-arrow": "38c89acb2dcc7e03c439e024520ca3e6c1a4352b46d82badbfbc22db2a6f248f",
            "reply": "e16ebf20e8cd8869c9ed6ac62049c6a4463950f2f3dfd8cc34a4f2ab01e25441",
            "search": "4a555920ee4706a0cc8d049af8c89fcb4bf810e20cf592f68adcd8b830e199c8",
            "send": "93b59a3c739f01b53a24ccedcc121c2d2cfac355b91b254a126ec35771c1075f",
            "star-clicked": "923d28e1b4dcbe0bbcb14185ce1638ae81993beea1ba731936ea593727d76241",
            "star": "bdc602208c586f8ad33206870f47b76675d0b5ce7ff01abeb324e795ed865fb8",
        }.items()
    },
}
_FEED_ASSETS = {
    **_PINNED_JQUERY,
    **{
        f"common/special/social-media/{name}.png": digest
        for name, digest in {
            "like": "081ca9be70ab63ed5dab9d85ba237618347ec14862de1263dd5bda4e405be6e1",
            "like-hover": "9004c4a73690125bef7bf5e776f7b83fe1ea0483e84a3e7d3ea420f48d81a8c8",
            "reply": "638475aea2f7892e2f17268c9f0d5d726f8f447d616cbd3722945b80e528a276",
            "reply-hover": "306dd3f637969aa1484ee54cac8d25f4c1a3077a22981d085d3a3722a6680817",
            "retweet": "221131c2bf5f301b4050e403573504e7c8b484cf5a14f9e81ff7d52c4b80df1d",
            "retweet-hover": "680e7260366605c4c1a5c40ee974d6d7eda0a1f9a003a5755265ac085757d8db",
        }.items()
    },
}
SCENE_ASSETS.update(
    {
        "jquery": _PINNED_JQUERY,
        "flights": {
            **WIDGET_ICONS,
            "common/special/book-flight/domestic.js": "493982bee63ce225d2f380f6ced3d38e16abe65d0ac261b4c2286042f79c583f",
        },
        "food": {
            **_PINNED_JQUERY,
            **{
                f"common/special/order-food/{name}.png": digest
                for name, digest in {
                    "dairy": "17d40744e3988e48f0adc85da6bced4c7e32c9b60248bae1a86c0e7f5198d755",
                    "gluten-free": "c7d06d3cf1a290d0cdeaf0c4a1ce097547f17b28e9b240a5f6e81920ee46269a",
                    "meat": "7b850a80cd44a91ffd1996ce3387b60d421e9f472ce40120723bdcb4b7515ea6",
                    "peanuts": "bca724e5bd40e781e1ef216c2f2968914ac33bb68aa4b1a854e565577521e324",
                    "vegan": "6939b7172f01b44c663cca852d6095c6f062fc26cd587681da883b08c544c975",
                }.items()
            },
        },
        "cube": {
            "common/special/drag-cube/cube.css": "69497b56a0a62fd15f268e2b8d2469b2d44b1a74071be337d99f240ecb7f09c2",
            "common/special/drag-cube/cube.js": "1918a3d201bab64bcd070f8e4565162077a012ff5fead5c60f55bf886303c5f1",
            "common/special/drag-cube/blank.png": "47e44a83e8debe7374243e1a4e7b86917ad3922d21556fd9c74797ab4a9b4264",
        },
        "pagination": {
            **_PINNED_JQUERY,
            "common/special/search-engine/jquery.twbsPagination.min.js": "201107d483fcdcfc15729d89ad2a79396b0bc3f8839a6b3b2e95e7af3f6db0fb",
        },
        "editor": {
            **_PINNED_JQUERY,
            "common/special/text-editor/quill.snow.css": "f30ae6c12c7dbf1bbcad25904abfef7dc56340f482ed4ba71cd5d05bffefcbbb",
            "common/special/text-editor/quill.min.js": "86c95c548361e9963f42564fb712f5d76d562b2cca1299e22f885b937da9d90d",
        },
        "inbox": _INBOX_ASSETS,
        "inbox-language": {
            **_INBOX_ASSETS,
            "common/special/email-inbox-nl/templates.js": "7f310ee07564a625ab48d8e12eb98cfcdc760e6c864339bb11ac9516855242e7",
        },
        "feed-menu": {
            **_FEED_ASSETS,
            "common/special/social-media/more.png": "042ccf7b9d9fd3ee4947dd8b5b00016b21e331df78292680c57af2893ffe8c04",
            "common/special/social-media/more-hover.png": "de705992298ad7e37f23da48e6f54f199f4c96222d88fab7afbf696cc81504ff",
        },
        "feed-selection": {
            **_FEED_ASSETS,
            "common/special/social-media/share.png": "596fcc3e8289818de8c67643e55d6cdcee41cd6c6054c526d1b4140fe0b1839c",
            "common/special/social-media/share-hover.png": "8520b8ff076a130679f5cd2d57c2d76d3af83fc45e49118d7fcb5714ae7867f3",
        },
        "checkbox-digits": {
            f"common/special/checkbox-numbers/ch_{digit}.png": digest
            for digit, digest in enumerate(
                (
                    "232c7f3106837500910564d35155f1a06a2d95f8939f87c9b5d0801dc48c55fe",
                    "69a408b3f1859c4e3ef5973a5362322f2df740dccb59c4448dba5b430cc89c05",
                    "5fa4fae7ee713a9d75fddb5064236ac2e1645217e2379f9732b83731b618a5ec",
                    "112e0b4e5e1cad652821a3c0431b7a9c0afb9985c00afaf9451791933c15b2d7",
                    "90e297031a9fecd6016d4227d068a49c31b26cc212648a024eeff9e182fc05a0",
                    "872e25c4eba83f49a3806406fd0722c401343fabffebd6987729f8aeaafba7f9",
                    "300589af6b4fcb48f6ffa730b278d44c4794e14dba37ea9a2f8f4af49e3a99d3",
                    "a33bdeb6f61c84f278527b64992ba7b109f85c34611667c6063f28bee19b63cd",
                    "cbc46ab5434b5c409587896318e7ba054c74cad1087616a4d88db1b9e9d2323b",
                    "27e96b8b591249ec37ac703941c4500df289fd00bea9bc1f7e40dfca496e72ea",
                )
            )
        },
    }
)
SHAPE_NODES = "#area_svg > :is(circle, rect, polygon, text)"
MOVABLE_SHAPES = "#area_svg > :is(circle, rect:not([id=shape-container]), polygon)"
PIE_LABELS = "#divWheel [id=wheelnav-divWheel-spreadertitle], #divWheel text[id*='-title-']"
DROPDOWN_LABELS = (
    ".selectric .button, .selectric-items:visible li:not([data-index='0']), #buttons button"
)
BOARD_CELLS = tuple(f"Cell {index + 1}" for index in range(9))
PIXEL_CELLS = tuple(f"Pixel {index + 1}" for index in range(28))
MOVIE_INPUTS = "#area input[type=text]"
MOVIE_SUBMIT = "#area > button, #area .submit-row > button, #area div.final, #area div.ui-submit"
SEARCH_CONTROLS = (
    "#search, #page-content .search-title, " "#pagination li:not(.first, .last, .prev, .next) > a"
)
INBOX_CONTROLS = (
    "#main:not(.hide) .email-thread, "
    "#email:not(.hide) :is(#close-email, .email-actions .trash, .email-actions .star, "
    ".email-reply, .email-forward), #reply:not(.hide) #close-reply, "
    "#forward:not(.hide) #close-forward"
)
DIRECTORY_CONTROLS = "#contact .property a, #pagination li:not(.first, .last, .disabled) > a"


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
    check_labels: tuple[str, ...] = ()
    field_labels: tuple[str, ...] = ()
    keep_prompt: bool = False
    wait_accordion: bool = False
    optional_field: bool = False
    empty_fragment: bool = False


def _inbox_task(class_name, digest, scene_assets="inbox"):
    return _TaskSpec(
        class_name,
        digest,
        ("click", "fill", "submit"),
        labels=INBOX_CONTROLS,
        label_mode="inbox",
        field="#reply:not(.hide) #reply-text, #forward:not(.hide) .forward-sender",
        optional_field=True,
        context="#area",
        context_mode="inbox",
        context_size=(2, 13),
        submit="#reply:not(.hide) #send-reply, #forward:not(.hide) #send-forward",
        scene_assets=scene_assets,
    )


def _credential_task(class_name, digest, field_labels, popup=False):
    return _TaskSpec(
        class_name,
        digest,
        ("fill-field", "submit", "focus", "click") if popup else ("fill-field", "submit"),
        labels="#form input, #popup button" if popup else "#form input",
        label_mode="credential-form",
        context="#area",
        context_mode="credential-form",
        context_size=2,
        fields="#form input",
        field_labels=field_labels,
    )


def _flight_task(class_name, digest):
    return _TaskSpec(
        class_name,
        digest,
        ("flight-query", "click"),
        labels=FLIGHT_CONTROLS,
        label_mode="flight-menu",
        context="#area",
        context_mode="flight-menu",
        context_size=(5, 8),
        widget_assets=True,
        scene_assets="flights",
    )


TASKS = {
    "book-flight": _flight_task(
        "BookFlightTask", "4f1111aa722cb39e064d4628efde66bda872cf0aace1dd7156f0622de3e1a5d6"
    ),
    "book-flight-nodelay": _flight_task(
        "BookFlightNodelayTask", "2385f31793c9ae4bb63b44ad376b39da49187fe152161bee3a8b5a2701c2ec54"
    ),
    "enter-password": _credential_task(
        "EnterPasswordTask",
        "fb9dc861a5bacbeaf60da75736b83ba98f4681f06d1bb6fc09b05f4bd7092f6e",
        _PASSWORD_LABELS,
    ),
    "login-user": _credential_task(
        "LoginUserTask",
        "378df4b6bf6f9100319eff052fdcd25d718916f4812b28a4d5581370ff08b692",
        _LOGIN_LABELS,
    ),
    "login-user-popup": _credential_task(
        "LoginUserPopupTask",
        "fee60f75e96b5bc7e697ad04418fe9e3ea3ef57e224250fbbd20d024323c4900",
        _LOGIN_LABELS,
        popup=True,
    ),
    "order-food": _TaskSpec(
        "OrderFoodTask",
        "7bb53c663b13fad34c154d31032baba300bd2d51337e77f2936ee9c845aa6703",
        ("click",),
        labels=FOOD_CONTROLS,
        label_mode="food-menu",
        context="#area .food-item",
        context_mode="food-menu",
        context_size=12,
        scene_assets="food",
    ),
    "stock-market": _TaskSpec(
        "StockMarketTask",
        "c4ab52236a8bc890f14af19dfac8264334d9583b8eb3c12d77aec67570fc6ae2",
        ("buy-below",),
        context="#stock-symbol",
        context_mode="market-quote",
        context_size=1,
        scene_assets="shapes",
    ),
    "terminal": _TaskSpec(
        "TerminalTask",
        "693d6df21b79ce13bb8480deded301893862acb26f642e09181cbea77fe42d29",
        ("list-mock-files", "remove-mock-file"),
        context="#terminal-contents",
        context_mode="mock-terminal",
        context_size=(1, 7),
        scene_assets="jquery",
    ),
    "text-transform": _TaskSpec(
        "TextTransformTask",
        "1f13ffbf1aebdce6e99bee1e06e368c4c7382b712fe47ce8ab80febc7562f44f",
        ("fill", "submit"),
        field="#tt",
        context="#area #captcha > span:visible",
        context_mode="transformed-text",
        context_size=1,
    ),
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
    "ascending-numbers": _TaskSpec(
        "AscendingNumbersTask",
        "685383d765b820c59c3b92c4b195d97e3822ea5f5a8219dc1ceb1c2dc6e0443f",
        ("click",),
        labels="#area_svg text, #area_svg rect.rect",
        label_mode="tiles",
        context="#area_svg text, #area_svg rect.rect",
        context_mode="tiles",
        context_size=(0, 5),
        scene_assets="shapes",
    ),
    "choose-date-medium": _TaskSpec(
        "ChooseDateMediumTask",
        "3fff3638d39d0daa0597a0fb5fa6b26fa95aaad32c93083964e35a8a2dd29fbc",
        ("click", "submit"),
        labels="#datepicker, #ui-datepicker-div:visible a:not(.ui-state-disabled)",
        label_mode="calendar-pages",
        field="#datepicker",
        context="#ui-datepicker-div:visible .ui-datepicker-title",
        context_size=(0, 1),
        widget_assets=True,
        scene_assets="widget-icons",
    ),
    "choose-date-nodelay": _TaskSpec(
        "ChooseDateNodelayTask",
        "2b95bcc31ac69ba3cb5e8712b079146317f28806552f4649b8fa07af29b27e0f",
        ("click", "submit"),
        labels="#datepicker, #ui-datepicker-div:visible a:not(.ui-state-disabled)",
        label_mode="calendar-pages",
        field="#datepicker",
        context="#ui-datepicker-div:visible .ui-datepicker-title",
        context_size=(0, 1),
        widget_assets=True,
        scene_assets="widget-icons",
    ),
    "click-collapsible": _TaskSpec(
        "ClickCollapsibleTask",
        "4acc2665fec3c3af1d9b9c55e56b3c4a015e3be6622973be75e70fe246b87afd",
        ("click", "submit"),
        labels="#area h3",
        context="#area h3",
        context_mode="expanded",
        context_size=1,
        widget_assets=True,
        widget_hacks=True,
        wait_accordion=True,
    ),
    "click-collapsible-2": _TaskSpec(
        "ClickCollapsible2Task",
        "b3a82fda117ad8f72e534206bb4d87a9df8520e264de6ebb9e557b2aa64fcec7",
        ("click",),
        labels="#area h3, #area .alink:visible",
        navigation_labels=("Section #1", "Section #2", "Section #3"),
        widget_assets=True,
        widget_hacks=True,
        wait_accordion=True,
    ),
    "click-menu": _TaskSpec(
        "ClickMenuTask",
        "43ff374bed038fb35691805694f0f09f50bdc9b954b2c3fd7135f5f91224fd2b",
        ("hover", "click"),
        labels="#menu li > div:visible",
        widget_assets=True,
        widget_hacks=True,
        scene_assets="widget-icons",
    ),
    "click-menu-2": _TaskSpec(
        "ClickMenu2Task",
        "c6002c55f68d649395e05a94187de23d73ec62eeec981cc3a1b6cf851735f845",
        ("hover", "click"),
        labels="#open-menu, #menu li:not(.ui-state-disabled) > div:visible",
        context="#menu li:not(.ui-state-disabled) > div:visible",
        context_mode="menu-icons",
        context_size=(1, 12),
        keep_prompt=True,
        widget_assets=True,
        scene_assets="widget-icons",
    ),
    "click-tab-2-easy": _TaskSpec(
        "ClickTab2EasyTask",
        "080806551b413870f1f2c17295b5bf5b0dda84b2d0ca67bba8a9d8bbd147e20a",
        ("click",),
        labels="#area .ui-tabs-anchor, #area .alink:visible",
        navigation_labels=("Tab #1",),
        widget_assets=True,
        widget_hacks=True,
    ),
    "count-sides": _TaskSpec(
        "CountSidesTask",
        "507646195382fb14bbdc7c18137bc6d16af4b58ee479cbdb5c0aaf371015503e",
        ("click",),
        labels="#form > button",
        context="#c",
        context_mode="polygon",
        context_size=1,
    ),
    "form-sequence": _TaskSpec(
        "FormSequenceTask",
        "27b9ae3726812211a0c55a8f26ebc5599d05d654df91fdebcde41b8143cfb585",
        ("adjust", "check", "uncheck", "submit"),
        labels="#slider .ui-slider-handle, #area input[type=checkbox]",
        fixed_labels=("Slider 1", "1st", "2nd", "3rd"),
        checks="#area input[type=checkbox]",
        check_labels=("1st", "2nd", "3rd"),
        context="#val",
        context_size=1,
        widget_assets=True,
    ),
    "form-sequence-2": _TaskSpec(
        "FormSequence2Task",
        "b2b062935c33930fc702eb7500c8f41eceb8e4d1fcdca7aefb9ad4a70c9d68ea",
        ("check", "fill-field", "submit"),
        labels="#area input",
        fixed_labels=("Radio 1st", "Radio 2nd", "Radio 3rd", "Text 1st", "Text 2nd", "Text 3rd"),
        checks="#area input[type=radio]",
        check_labels=("Radio 1st", "Radio 2nd", "Radio 3rd"),
        fields="#area input[type=text]",
        field_labels=("Text 1st", "Text 2nd", "Text 3rd"),
        widget_assets=True,
    ),
    "highlight-text": _TaskSpec(
        "HighlightTextTask",
        "b689f7e4f328856d4da0950d5ec7f8fb61e1bd35da11cf192d9608b2f6a0041a",
        ("highlight", "submit"),
        labels="#randomText",
        fixed_labels=("Paragraph",),
        context="#randomText",
        context_mode="selection",
        context_size=2,
    ),
    "highlight-text-2": _TaskSpec(
        "HighlightText2Task",
        "a8c3ff19f24649f7b0eb42d36b4a69e12336510fbceb1761d3815160e2e8b1d8",
        ("highlight", "submit"),
        labels="#randomText p",
        fixed_labels=("1st", "2nd", "3rd"),
        context="#randomText p",
        context_mode="selection",
        context_size=4,
    ),
    "use-autocomplete": _TaskSpec(
        "UseAutocompleteTask",
        "adae9f156209bde36c9ab134d7c06efecb2567921ce4d3a7cb6d203d11b6195f",
        ("fill", "click", "submit"),
        labels=".ui-autocomplete li:visible",
        label_can_disappear=True,
        field="#tags",
        widget_assets=True,
    ),
    "visual-addition": _TaskSpec(
        "VisualAdditionTask",
        "42fa2a627721582d2dae15716e59691ac1e87ade875dc2be21db167ccd935b4d",
        ("fill", "submit"),
        field="#math-answer",
        context="#visual-1, #visual-2",
        context_mode="blocks",
        context_size=2,
    ),
    "bisect-angle": _TaskSpec(
        "BisectAngleTask",
        "cf7f3a19d0fdb8d90f6b9bdfb7fb5140864afc0c97cd6ede194c4a41d2cdd94f",
        ("mark", "submit"),
        context="#svg-grid :is(.init-blue, .init-black, #blue-circle)",
        context_mode="points",
        context_size=(3, 4),
        pointer="#svg-grid",
        scene_assets="shapes",
    ),
    "choose-date": _TaskSpec(
        "ChooseDateTask",
        "06688c63a7ee3c1308ffd5f8382614ac42c85b2e31c012ec167b2b089ebf028e",
        ("click", "submit"),
        labels="#datepicker, #ui-datepicker-div:visible a:not(.ui-state-disabled)",
        label_mode="calendar-pages",
        field="#datepicker",
        context="#ui-datepicker-div:visible .ui-datepicker-title",
        context_size=(0, 1),
        widget_assets=True,
        scene_assets="widget-icons",
    ),
    "click-pie": _TaskSpec(
        "ClickPieTask",
        "4bed38697d9256da42cf166e3d584083a3f1d206d0504e6f62ea03ce3bbd0fcf",
        ("click",),
        labels=PIE_LABELS,
        label_mode="pie",
        label_can_disappear=True,
        widget_assets=True,
        scene_assets="pie",
    ),
    "click-pie-nodelay": _TaskSpec(
        "ClickPieNodelayTask",
        "e275a3c2a548d8a1edc6248c4cd28ec27e6329c1024ba9f26c59e527c03080f9",
        ("click",),
        labels=PIE_LABELS,
        label_mode="pie",
        label_can_disappear=True,
        widget_assets=True,
        scene_assets="pie",
    ),
    "click-tab-2-medium": _TaskSpec(
        "ClickTab2MediumTask",
        "da48717ecd9ba9bb89973378169625381df3a6eaaa0661300a88d8fcc396572a",
        ("click",),
        labels="#area .ui-tabs-anchor, #area .alink:visible",
        navigation_labels=("Tab #1", "Tab #2"),
        widget_assets=True,
        widget_hacks=True,
    ),
    "drag-circle": _TaskSpec(
        "DragCircleTask",
        "d850df933ee6acbb1b64fa7c1dc75470822e9a1e784882f6e1fddd0e68f5f5ef",
        ("drag", "submit"),
        context="#area .black-circle",
        context_mode="translation",
        context_size=1,
        pointer="#area .black-circle",
        directions=("left", "right", "up", "down"),
        scene_assets="shapes",
    ),
    "drag-items-grid": _TaskSpec(
        "DragItemsGridTask",
        "062ebaad2a0a6954f1d77b8e04b64f16c8ec5deda3b704e83af0263ef8965894",
        ("reorder",),
        labels="#sortable li > div",
        label_mode="grid-list",
        widget_assets=True,
        widget_hacks=True,
    ),
    "drag-shapes": _TaskSpec(
        "DragShapesTask",
        "9e31db775760e0df0ffc0a933a0566ae6c2bf3cb0acb365c4524cbb6492e3116",
        ("place", "submit"),
        labels=MOVABLE_SHAPES,
        label_mode="spatial-shapes",
        context="#area_svg",
        context_mode="transfers",
        context_size=5,
        pointer="#area_svg",
        scene_assets="shapes",
    ),
    "drag-shapes-2": _TaskSpec(
        "DragShapes2Task",
        "8d0c105e74af92b99e51324a3cc3f441dd1d7f4e1d97e8d5e862b76438269f90",
        ("place", "submit"),
        labels=MOVABLE_SHAPES,
        label_mode="spatial-shapes",
        context="#area_svg",
        context_mode="transfers",
        context_size=7,
        pointer="#area_svg",
        scene_assets="shapes",
    ),
    "draw-circle": _TaskSpec(
        "DrawCircleTask",
        "2cafe6664ee744cc5e833ab1b3b84d520c4cd21d2850b1a2672a2bbcb1013893",
        ("stroke", "submit"),
        context="#area svg",
        context_mode="drawing",
        context_size=(1, 2),
        pointer="#area svg",
        submit="#controls button",
        scene_assets="drawing",
    ),
    "draw-line": _TaskSpec(
        "DrawLineTask",
        "be3dc88886be23e1848d65ffb646b26e02adeb2224760dee1136ee0c7e70f0c8",
        ("stroke", "submit"),
        context="#area svg",
        context_mode="drawing",
        context_size=(1, 2),
        pointer="#area svg",
        submit="#controls button",
        scene_assets="drawing",
    ),
    "form-sequence-3": _TaskSpec(
        "FormSequence3Task",
        "a608dd832610cd8ebef6ba361000c56bb2bb42ea01e0d1da7e64cd2f5eb44a40",
        ("click",),
        labels=DROPDOWN_LABELS,
        label_mode="dropdown",
        context=".selectric .label",
        context_mode="dropdown",
        context_size=1,
        widget_assets=True,
        scene_assets="dropdown",
    ),
    "right-angle": _TaskSpec(
        "RightAngleTask",
        "19c8f30dad37352afaf0e857c89a8fa53331eafbfc912feab3acb4fa35b0b789",
        ("mark", "submit"),
        context="#svg-grid :is(#init-blue, #init-black, #blue-circle)",
        context_mode="points",
        context_size=(2, 3),
        pointer="#svg-grid",
        scene_assets="shapes",
    ),
    "tic-tac-toe": _TaskSpec(
        "TicTacToeTask",
        "7937e190ba7d827f906075417c1d8560d45135075d3666ecc5a40d49232af923",
        ("click",),
        labels=".ttt-row > span",
        fixed_labels=BOARD_CELLS,
        context=".ttt-row > span",
        context_mode="game-board",
        context_size=9,
        scene_assets="game-board",
    ),
    "use-colorwheel": _TaskSpec(
        "UseColorwheelTask",
        "c8c9c698211f9fa0164c2f6dfe78cd9483efb8e81c400a3dee8f8e640570154c",
        ("fill", "submit"),
        field="#col",
        scene_assets="color-picker",
    ),
    "use-colorwheel-2": _TaskSpec(
        "UseColorwheel2Task",
        "da37ad0b27f24556115df0a09da02ca74f97b7bd227a5d0bd53a095f5e1ef245",
        ("fill", "submit"),
        field="#col",
        context="#query .cc",
        context_mode="swatch",
        context_size=1,
        keep_prompt=True,
        scene_assets="color-picker",
    ),
    "click-checkboxes-soft": _TaskSpec(
        "ClickCheckboxesSoftTask",
        "2cf9530da48c9f87dd84318db17a1a617856e20312237f4964d78eef37a81b60",
        ("check", "uncheck", "submit"),
        labels="#boxes label",
        checks="#boxes input[type=checkbox]",
        widget_assets=True,
    ),
    "click-test": _TaskSpec(
        "ClickTestTask",
        "daa326de996985f6dc7d0a9d4d071d69685e809f05576d328f0764f1c66a8aa4",
        ("click",),
        labels="#area button",
    ),
    "click-test-2": _TaskSpec(
        "ClickTest2Task",
        "8f48bfe4d45a5ec736e38651bd501438d3252f639cd0fdd6547eafa141708d47",
        ("click",),
        labels="#area button",
    ),
    "click-test-transfer": _TaskSpec(
        "ClickTestTransferTask",
        "d898157feacd5c08497f7a0c4c7b1dc8e0360b7efea62122d6076ad623f302d2",
        ("click",),
        labels="#area button",
    ),
    "copy-paste": _TaskSpec(
        "CopyPasteTask",
        "2a9596734936dfa3bd55dba3abab9a379f876c4c6ca54ae6805e7e181b658c12",
        ("fill", "submit"),
        field="#answer-input",
        context="#area textarea",
        context_mode="source-text",
        context_size=1,
    ),
    "copy-paste-2": _TaskSpec(
        "CopyPaste2Task",
        "e33b4236820bfc6b165efd523a8102c848bb399a65cb90e97cdb8c6834c555cc",
        ("fill", "submit"),
        field="#answer-input",
        context="#area textarea",
        context_mode="source-text",
        context_size=3,
    ),
    "daily-calendar": _TaskSpec(
        "DailyCalendarTask",
        "312a0f44ede576652c9db6e6e7d9b4f4d1d836a429faaf963abf6ac35cc865cb",
        ("slot-range", "fill", "submit"),
        field="#event-name",
        optional_field=True,
        context="#area",
        context_mode="day-planner",
        context_size=(3, 5),
        submit="#create-event .create",
        scene_assets="jquery",
    ),
    "drag-cube": _TaskSpec(
        "DragCubeTask",
        "d47bf550826029079166e8701e2842aa6504fb37ec157af17613d7e24acdb0a6",
        ("orient", "submit"),
        context=".cube .cube-image.active",
        context_mode="cube",
        context_size=1,
        pointer="#wrapper .viewport",
        scene_assets="cube",
    ),
    "generate-number": _TaskSpec(
        "GenerateNumberTask",
        "9e911715129bdfbc579bd20e4938d80667de8fc1a76d04181a85f032dcb7551f",
        ("click", "submit"),
        labels="#generate",
        context="#display-number",
        context_mode="number-draw",
        context_size=1,
        submit="#submit",
        scene_assets="jquery",
    ),
    "hot-cold": _TaskSpec(
        "HotColdTask",
        "80c3f1bce92c1a6e188409648e7557842ec3321a26610c6dc36ada10290c36bc",
        ("probe", "point-click"),
        context="#display",
        context_mode="heat-signal",
        context_size=1,
        pointer="#touch-area",
        scene_assets="jquery",
    ),
    "multi-layouts": _TaskSpec(
        "MultiLayoutsTask",
        "e3037895be59fc09cc9b24d9db59150e2f555911176a1ea588b645da5c612f67",
        ("fill-field", "submit"),
        labels=MOVIE_INPUTS,
        label_mode="movie-form",
        fields=MOVIE_INPUTS,
        submit=MOVIE_SUBMIT,
        scene_assets="jquery",
    ),
    "multi-orderings": _TaskSpec(
        "MultiOrderingsTask",
        "f139ef6ad9c53d1448a4e90d9b30f896a0864d4659512728048426688e19cf42",
        ("fill-field", "submit"),
        labels=MOVIE_INPUTS,
        label_mode="movie-form",
        fields=MOVIE_INPUTS,
        submit=MOVIE_SUBMIT,
        scene_assets="jquery",
    ),
    "number-checkboxes": _TaskSpec(
        "NumberCheckboxesTask",
        "141c283ffd63514deba3cd1bd288931c8afdd301af0e3699942ede82a978fc88",
        ("check", "uncheck", "submit"),
        labels="#checkboxes input",
        fixed_labels=PIXEL_CELLS,
        checks="#checkboxes input",
        context="#area aside div:visible img",
        context_mode="digit-grid",
        context_size=1,
        scene_assets="checkbox-digits",
    ),
    "search-engine": _TaskSpec(
        "SearchEngineTask",
        "6bc2c629001797b047d540ceac33d967445830cc2e0c4426c40364c726350020",
        ("fill", "click"),
        labels=SEARCH_CONTROLS,
        label_mode="search-results",
        field="#search-text",
        context="#area",
        context_mode="search-results",
        context_size=(1, 4),
        scene_assets="pagination",
        empty_fragment=True,
    ),
    "text-editor": _TaskSpec(
        "TextEditorTask",
        "d376e4a8e0eafae58937222fd97e1c608d5abacb9f8fe19ab5408dec26e85811",
        ("format-text", "submit"),
        context="#editor .ql-editor",
        context_mode="editor",
        context_size=(1, 32),
        scene_assets="editor",
    ),
    "email-inbox": _inbox_task(
        "EmailInboxTask", "36f541a8e31a4f1203d3cb4eb49c1a0e5b2e490d9168189afab9641c0bc758f7"
    ),
    "email-inbox-delete": _inbox_task(
        "EmailInboxDeleteTask", "1b025017f9660b370534487e0284d5eb3646a0c0a28b242c7a1b53bc7b468ee4"
    ),
    "email-inbox-forward": _inbox_task(
        "EmailInboxForwardTask", "6dc1a9ae04f523ac0ab58d111be6917fdd3d9bcad782eec998d9c08f2dcf1952"
    ),
    "email-inbox-forward-nl": _inbox_task(
        "EmailInboxForwardNlTask",
        "8cb335cb0ecd4f09d2a871c1a6854f96c21f14b69b70c66e2e674f3f56debe2a",
    ),
    "email-inbox-forward-nl-turk": _inbox_task(
        "EmailInboxForwardNlTurkTask",
        "8421aa0a0bf67cbff225276db7426caf61b54b316a033287f4864d53850f856f",
        "inbox-language",
    ),
    "email-inbox-important": _inbox_task(
        "EmailInboxImportantTask",
        "a83cfb9dd26d2e050f4ebae79c1f74dbd9221bf6f17fb15c735b1bb3a336beff",
    ),
    "email-inbox-nl-turk": _inbox_task(
        "EmailInboxNlTurkTask",
        "7716b92d4aa5e6aef8eefd4601d0a5c9c4933173e366eda5cf0afb928680b463",
        "inbox-language",
    ),
    "email-inbox-noscroll": _inbox_task(
        "EmailInboxNoscrollTask", "b9618f2fc9e7123ba39937a24ce8fbe90efb68b3f0eed4dc39ab1effb2afd3bd"
    ),
    "email-inbox-reply": _inbox_task(
        "EmailInboxReplyTask", "7e10647e3301522ad35bbb92500089e58f45ad6a8db22f7b86887c25dbedbf4f"
    ),
    "email-inbox-star-reply": _inbox_task(
        "EmailInboxStarReplyTask",
        "a0b1c657ba8c180157ef46127fea323057b8cbbe2db64fc44e62ace6f66d4c67",
    ),
    "social-media": _TaskSpec(
        "SocialMediaTask",
        "b954f8e8fd1db62a404feb80e29808e1a6bcd55192ae652c2f520e4ec6705647",
        ("post-control",),
        context="#area > .media",
        context_mode="feed-menu",
        context_size=(5, 9),
        scene_assets="feed-menu",
    ),
    "social-media-all": _TaskSpec(
        "SocialMediaAllTask",
        "5ba403cf66abd1a1d78122d134de9ce22b4d9ed22d071699291bf1f3195126fc",
        ("post-control", "submit"),
        context="#area > .media",
        context_mode="feed-selection",
        context_size=(5, 12),
        submit="#submitRow button",
        scene_assets="feed-selection",
    ),
    "social-media-some": _TaskSpec(
        "SocialMediaSomeTask",
        "da734f669863dc2684ca6cabe049a8ebb673d68970ac19cf7acc7769b9890234",
        ("post-control", "submit"),
        context="#area > .media",
        context_mode="feed-selection",
        context_size=(5, 12),
        submit="#submitRow button",
        scene_assets="feed-selection",
    ),
    "phone-book": _TaskSpec(
        "PhoneBookTask",
        "2b77ae66bba7f0db4b69f6c668a752f42ef45b166e18ab6f2c149476535c5974",
        ("click",),
        labels=DIRECTORY_CONTROLS,
        label_mode="directory",
        context="#area",
        context_mode="directory",
        context_size=2,
        scene_assets="pagination",
    ),
    "sign-agreement": _TaskSpec(
        "SignAgreementTask",
        "8524ee1fafeb6f4a76dd3cf0304da0ae2748d17b912eddf675f9b2d599764958",
        ("click", "fill", "scroll-edge"),
        labels="#area button",
        field="#name",
        context="#text-area",
        context_mode="agreement",
        context_size=2,
        pointer="#text-area",
        scene_assets="jquery",
    ),
    "buy-ticket": _TaskSpec(
        "BuyTicketTask",
        "fbb1bfcc569c6b9c1ce7b2fdbf46f7e4a3abddbc14b7cee1134cf6cfd6601bf3",
        ("click",),
        labels="#area .buy-ticket",
        label_mode="ticket-list",
        context="#area .flight",
        context_mode="ticket-list",
        context_size=4,
        widget_assets=True,
    ),
}
