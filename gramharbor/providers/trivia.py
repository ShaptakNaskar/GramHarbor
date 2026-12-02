import re
import time

from .base import Content, ProviderError, clean, normalize


DIFFICULTIES = {"easy", "medium", "hard"}
# CLI key -> Open Trivia DB category ID, The Trivia API category (where equivalent).
CATEGORIES = {
    "general": (9, "general_knowledge"), "books": (10, None),
    "film": (11, "film_and_tv"), "music": (12, "music"),
    "gaming": (15, None), "science": (17, "science"),
    "computers": (18, None), "math": (19, None),
    "sports": (21, "sport_and_leisure"), "geography": (22, "geography"),
    "history": (23, "history"), "art": (25, "arts_and_literature"),
    "animals": (27, None),
}
ALIASES = {"video-games": "gaming", "video_games": "gaming", "movies": "film",
           "tech": "computers", "general-knowledge": "general", "sports-and-leisure": "sports"}
OPEN_LABELS = {
    "General Knowledge": "general", "Entertainment: Books": "books",
    "Entertainment: Film": "film", "Entertainment: Music": "music",
    "Entertainment: Video Games": "gaming", "Science & Nature": "science",
    "Science: Computers": "computers", "Science: Mathematics": "math",
    "Sports": "sports", "Geography": "geography", "History": "history",
    "Art": "art", "Animals": "animals",
}
TRIVIA_LABELS = {label: key for key, (_, label) in CATEGORIES.items() if label}
OPEN_CREDIT = "Open Trivia DB (opentdb.com) · CC BY-SA 4.0 · adapted"
OPTIONAL_CREDIT = "The Trivia API (the-trivia-api.com) · CC BY-NC 4.0 · adapted"


def filters(query):
    category = difficulty = ""
    for token in query.casefold().split():
        if token in DIFFICULTIES and not difficulty:
            difficulty = token
        elif (key := ALIASES.get(token, token)) in CATEGORIES and not category:
            category = key
        else:
            raise ValueError("Use a trivia category and/or easy, medium or hard.")
    return category, difficulty


def question(source, row, safety):
    if not isinstance(row, dict):
        return None
    if source == "opentdb":
        if row.get("type") != "multiple":
            return None
        prompt = row.get("question")
        answer, distractors = row.get("correct_answer"), row.get("incorrect_answers")
        category = OPEN_LABELS.get(clean(row.get("category")), "")
        credit = OPEN_CREDIT
    else:
        if row.get("type") != "text_choice" or not isinstance(row.get("question"), dict):
            return None
        prompt = row["question"].get("text")
        answer, distractors = row.get("correctAnswer"), row.get("incorrectAnswers")
        category = TRIVIA_LABELS.get(clean(row.get("category")), "")
        credit = OPTIONAL_CREDIT
    if not isinstance(distractors, list) or len(distractors) != 3:
        return None
    prompt = clean(prompt)
    options = tuple(clean(value, 140) for value in (answer, *distractors))
    difficulty = clean(row.get("difficulty"), 16)
    if (not prompt or not all(options) or len({normalize(option) for option in options}) != 4
            or difficulty not in DIFFICULTIES or not safety.permits(prompt, *options)):
        return None
    return Content("trivia", source, prompt, options, category, difficulty, credit)


class OpenTrivia:
    root = "https://opentdb.com"
    interval = 5.2

    def __init__(self, http, cache):
        self.http, self.cache = http, cache

    async def request(self, path, params):
        data = await self.http.get("opentdb", self.root + path, params=params, interval=self.interval)
        if not isinstance(data, dict) or type(data.get("response_code")) is not int:
            raise ProviderError("Invalid Open Trivia DB response.")
        if data["response_code"] == 5:
            self.cache.cooldown("opentdb", time.time() + 10.4)
            raise ProviderError("Open Trivia DB rate limit.")
        return data

    async def token(self, previous=""):
        params = {"command": "reset", "token": previous} if previous else {"command": "request"}
        data = await self.request("/api_token.php", params)
        if previous and data["response_code"] == 3:
            return await self.token()
        token = data.get("token")
        if data["response_code"] != 0 or not isinstance(token, str) or not re.fullmatch(
            r"[A-Za-z0-9_-]{16,160}", token
        ):
            raise ProviderError("Open Trivia DB could not issue a session token.")
        self.cache.set_meta("opentdb.session", [token, time.time()])
        return token

    async def fetch(self, category, difficulty, safety, amount=12):
        session = self.cache.meta("opentdb.session")
        token = session[0] if session and time.time() - session[1] < 5.9 * 3600 else await self.token()
        parameters = {"amount": min(50, max(1, amount)), "type": "multiple"}
        if category:
            parameters["category"] = CATEGORIES[category][0]
        if difficulty:
            parameters["difficulty"] = difficulty
        recovered = False
        for _ in range(4):
            data = await self.request("/api.php", parameters | {"token": token})
            code = data["response_code"]
            if code == 0:
                rows = data.get("results")
                if not isinstance(rows, list):
                    raise ProviderError("Open Trivia DB response has no question list.")
                self.cache.set_meta("opentdb.session", [token, time.time()])
                return [item for row in rows[:parameters["amount"]]
                        if (item := question("opentdb", row, safety))
                        and (not category or item.category == category)
                        and (not difficulty or item.difficulty == difficulty)]
            if code == 1:
                if parameters["amount"] == 1:
                    return []
                parameters["amount"] = 1
            elif code in {3, 4} and not recovered:
                token = await self.token(token if code == 4 else "")
                recovered = True
            else:
                raise ProviderError(f"Open Trivia DB returned response code {code}.")
        return []


async def optional_trivia(http, category, difficulty, safety):
    params = {"limit": 10}
    if category:
        label = CATEGORIES[category][1]
        if not label:
            return []
        params["categories"] = label
    if difficulty:
        params["difficulties"] = difficulty
    rows = await http.get("thetriviaapi", "https://the-trivia-api.com/v2/questions", params=params)
    if not isinstance(rows, list):
        raise ProviderError("Invalid question list.")
    return [item for row in rows[:10] if (item := question("thetriviaapi", row, safety))
            and (not category or item.category == category)
            and (not difficulty or item.difficulty == difficulty)]
