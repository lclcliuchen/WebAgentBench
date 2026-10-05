"""Decisions for local text transfer, selection and movie-search forms."""

import re

_WORD_GROUPS = {
    "size-large": "big enormous gigantic huge large",
    "size-small": "little mini petite small tiny",
    "color-red": "crimson red scarlet vermillion vermilion",
    "joy": "cheerful delighted gleeful happy joyful",
    "distress": "miserable sad sorrowful tragic unhappy",
    "anger": "angry furious irritated mad",
    "wrongdoing": "corrupt depraved evil immoral sinful wicked",
    "error": "erroneous incorrect mistaken wrong",
    "authenticity": "actual genuine real",
    "unusual": "odd peculiar strange unusual weird",
    "finish": "cease end finish halt stop",
    "fear": "afraid fearful frightened panicked scared terrified",
    "tranquility": "calm mild peaceful quiet serene",
    "age": "aged archaic old",
    "affection": "adore favor like love",
    "fatality": "assassinate kill murder",
    "retention": "keep maintain preserve retain sustain",
    "concealment": "camouflage conceal hide",
    "aversion": "despise detest dislike hate loathe",
    "humor": "amusing comical funny humorous laughable",
    "build": "chubby fat fleshy plump",
    "unwise": "dull dumb stupid unwise",
    "appetizing": "appetizing delectable delicious savory",
    "separation": "carve chop cut slice",
    "courage": "brave courageous fearless",
    "onset": "begin initiate launch start",
    "response": "answer reply response",
    "television": "television televisions tv tvs",
    "dwelling": "home homes house houses",
    "combustion": "fire fires flame flames",
    "porcine": "pig pork swine",
    "rabbit": "bunnies bunny rabbit rabbits",
    "vehicle": "automobile automobiles car cars vehicle vehicles",
    "water": "water",
}
_WORD_GROUP = {word: meaning for meaning, words in _WORD_GROUPS.items() for word in words.split()}
_MOVIE_LABELS = {"Genre", "Director", "Year"}


def _click(label):
    return {"type": "click", "label": label}


def _submit():
    return {"type": "submit"}


def _button(task, goal, frame):
    match = re.fullmatch(r"Click button (ONE|TWO)\.", goal)
    if match:
        return _click(match[1])
    if goal == "Click the button." and len(frame.labels) == 1:
        return _click(frame.labels[0])
    raise ValueError(f"Unrecognized MiniWoB button goal for {task!r}")


def _copy_text(task, goal, frame):
    index = 0
    if task == "copy-paste-2":
        match = re.fullmatch(r"Copy the text from the (1st|2nd|3rd) text area .+", goal)
        if match is None:
            raise ValueError("Unrecognized MiniWoB text-transfer source")
        index = int(match[1][0]) - 1
    source = frame.context[index]
    return _submit() if frame.value == source else {"type": "fill", "text": source}


def _set_marks(labels, checked, requested):
    for label, current, desired in zip(labels, checked, requested, strict=True):
        if current != desired:
            return {"type": "check" if desired else "uncheck", "label": label}
    return _submit()


def _synonyms(task, goal, frame):
    match = re.fullmatch(r"Select words similar to ([A-Za-z, ]+) and click Submit\.", goal)
    if match is None:
        raise ValueError("Unrecognized MiniWoB semantic selection goal")
    wanted = {_WORD_GROUP.get(word, word) for word in match[1].casefold().split(", ")}
    selected = [
        _WORD_GROUP.get(label.casefold(), label.casefold()) in wanted for label in frame.labels
    ]
    return _set_marks(frame.labels, frame.checked, selected)


def _checkbox_digits(task, goal, frame):
    return _set_marks(frame.labels, frame.checked, [bit == "1" for bit in frame.context[0]])


def _movie_reference(task, goal, frame):
    match = re.fullmatch(r"Search for (.+?) movies directed by (.+?) from year ([0-9]{4})\.", goal)
    if match is None:
        raise ValueError("Unrecognized MiniWoB movie search form")
    desired = dict(zip(("Genre", "Director", "Year"), match.groups(), strict=True))
    for label, current in zip(frame.labels, frame.fields, strict=True):
        if current != desired[label]:
            return {"type": "fill-field", "label": label, "text": desired[label]}
    return _submit()


def _draw_number(task, goal, frame):
    match = re.fullmatch(
        r"Generate (?:an (odd|even) number|a number (less|greater) than ([0-9]+)), then press submit\.",
        goal,
    )
    if match is None:
        raise ValueError("Unrecognized MiniWoB number condition")
    if frame.context == ("-",):
        return _click("Generate")
    number = int(frame.context[0])
    if match[1]:
        accepted = number % 2 == int(match[1] == "odd")
    else:
        threshold = int(match[3])
        accepted = number < threshold if match[2] == "less" else number > threshold
    return _submit() if accepted else _click("Generate")


def _search_reference(task, goal, frame):
    match = re.fullmatch(
        r'Use the textbox to enter "(.+?)" and press "Search", then find and click the ([1-9])(?:st|nd|rd|th) search result\.',
        goal,
    )
    if match is None:
        raise ValueError("Unrecognized MiniWoB search result goal")
    target, index = match[1], int(match[2]) - 1
    if frame.value != target:
        return {"type": "fill", "text": target}
    if not frame.context[0]:
        return _click("Search")
    page, position = divmod(index, 3)
    if frame.context[0] != str(page + 1):
        return _click(f"Page {page + 1}")
    return _click(f"Result {position + 1}")


def _validate_form_frame(spec, context, labels):
    if spec.label_mode == "movie-form" and (len(labels) != 3 or set(labels) != _MOVIE_LABELS):
        raise ValueError("Invalid MiniWoB movie input labels")
    mode = spec.context_mode
    if mode == "source-text" and any(not text.strip() or "\n" in text for text in context):
        raise ValueError("Invalid MiniWoB text source")
    if mode == "number-draw" and re.fullmatch(r"-|10|[0-9]", context[0]) is None:
        raise ValueError("Invalid MiniWoB generated number")
    if mode == "digit-grid" and re.fullmatch(r"[01]{28}", context[0]) is None:
        raise ValueError("Invalid MiniWoB example digit grid")
    if mode == "search-results":
        expanded = ("Search", "Result 1", "Result 2", "Result 3", "Page 1", "Page 2", "Page 3")
        if context == ("",) and labels == ("Search",):
            return
        if (
            labels != expanded
            or len(context) != 4
            or context[0] not in ("1", "2", "3")
            or any(not title for title in context[1:])
        ):
            raise ValueError("Invalid MiniWoB paginated search observation")


def _verify_form_transition(mode, frame, action, observed):
    if mode == "number-draw" and action.kind == "click":
        if observed.context == ("-",) or observed.terminated:
            raise ValueError("MiniWoB trace did not record a generated number")
        return True
    if mode == "search-results" and action.kind == "click":
        if action.value == "Search":
            if observed.context[0] != "1":
                raise ValueError("MiniWoB search did not reveal its first results page")
            return True
        if action.value.startswith("Page "):
            if observed.context[0] != action.value[-1]:
                raise ValueError("MiniWoB search did not select the requested results page")
            return True
        if not observed.terminated:
            raise ValueError("MiniWoB search result did not terminate the episode")
    return False


FORM_REFERENCES = {
    "click-checkboxes-soft": _synonyms,
    "click-test": _button,
    "click-test-2": _button,
    "click-test-transfer": _button,
    "copy-paste": _copy_text,
    "copy-paste-2": _copy_text,
    "generate-number": _draw_number,
    "multi-layouts": _movie_reference,
    "multi-orderings": _movie_reference,
    "number-checkboxes": _checkbox_digits,
    "search-engine": _search_reference,
}
