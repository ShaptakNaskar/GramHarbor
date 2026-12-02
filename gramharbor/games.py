import hashlib
import hmac
import re
import secrets
import time
import unicodedata
from uuid import uuid4

from telethon.tl.types import User

from .config import UserError
from .ui import code, italic, join, lines, paragraphs, pre, quote, shorten, wire


KINDS = {"ttt": "Tic-tac-toe", "connect4": "Connect Four", "rps": "Rock-paper-scissors",
         "hangman": "Hangman", "wordguess": "Word guessing", "numberguess": "Number guessing",
         "trivia": "Trivia"}
PUZZLE_GAMES = {"hangman", "wordguess", "trivia"}


def commitment(game_id, choice, salt):
    return hashlib.sha256(f"{game_id}:{choice}:{salt}".encode()).hexdigest()


def new_game(kind, chat, owner, opponent, ttl, puzzle=None):
    if kind in PUZZLE_GAMES and puzzle is None:
        raise ValueError("This game requires a prepared puzzle.")
    game = dict(id=uuid4().hex[:8], kind=kind, chat=chat, players=[owner, opponent],
                status="invited", until=time.time() + ttl, ttl=ttl, turn=0, winner=None)
    if kind == "ttt":
        game["board"] = "." * 9
    elif kind == "connect4":
        game["board"] = "." * 42
    elif kind == "rps":
        game.update(commits={}, choices={}, rps_mode="simple")
    elif kind in {"hangman", "wordguess"}:
        game.update(answer=puzzle["word"], guesses=[], misses=0)
    elif kind == "numberguess":
        game.update(answer=secrets.randbelow(100) + 1, low=1, high=100, guesses=0)
    elif kind == "trivia":
        choices = list(puzzle["choices"])
        correct = choices[0]
        secrets.SystemRandom().shuffle(choices)
        game.update(question=puzzle["prompt"], answer=[correct], options=choices, guesses=0)
    if puzzle:
        game.update(credit=puzzle["credit"], difficulty=puzzle["difficulty"])
        if puzzle.get("category"):
            game["category"] = puzzle["category"]
    return game


def finish(game, player=None, reason="finished"):
    game.update(status="done", winner=player, reason=reason)
    return game


def answer_key(value):
    value = unicodedata.normalize("NFKC", value).casefold().replace("’", "'")
    return " ".join(value.split()).strip(" .!?")


def has_line(board, index, width, height, target):
    column, row = index % width, index // width
    sign = board[index]
    for dx, dy in ((1, 0), (0, 1), (1, 1), (1, -1)):
        count = 1
        for direction in (-1, 1):
            x, y = column + dx * direction, row + dy * direction
            while 0 <= x < width and 0 <= y < height and board[y * width + x] == sign:
                count += 1
                x, y = x + dx * direction, y + dy * direction
        if count >= target:
            return True
    return False


def rps_move(game, player, guess):
    args = guess.split()
    key = str(player)
    if game.get("rps_pending"):
        raise UserError("The host commitment is awaiting publication. Try again shortly.")
    if game.get("rps_mode") == "simple" and len(args) == 1 and args[0] in {"rock", "paper", "scissors"}:
        if player != game["players"][1] or not game.get("owner_choice"):
            raise UserError("The host must lock a choice in Saved Messages first.")
        first = game["players"][0]
        a, salt = game["owner_choice"], game["owner_salt"]
        b = args[0]
        wins_against = {"rock": "scissors", "paper": "rock", "scissors": "paper"}
        winner = None if a == b else first if wins_against[a] == b else player
        game["proof"] = f"{a} / {salt}"
        finish(game, winner, f"{a} vs {b}")
        return "Both choices recorded."
    if len(args) == 2 and args[0] == "commit" and re.fullmatch(r"[a-f0-9]{64}", args[1]):
        if key in game["commits"]:
            raise UserError("Your commitment is already locked.")
        if game.get("owner_choice"):
            raise UserError("This game already uses the simple choice mode.")
        game["rps_mode"] = "commit"
        game["commits"][key] = args[1]
        return "Commitment recorded."
    if (len(args) == 3 and args[0] == "reveal" and args[1] in {"rock", "paper", "scissors"}
            and re.fullmatch(r"[A-Za-z0-9_-]{16,80}", args[2])):
        if len(game["commits"]) != 2 or key in game["choices"]:
            raise UserError("Reveal once, after both commitments are recorded.")
        if not hmac.compare_digest(game["commits"][key], commitment(game["id"], args[1], args[2])):
            raise UserError("The reveal does not match your commitment.")
        game["choices"][key] = args[1]
        if len(game["choices"]) == 2:
            first, second = game["players"]
            a, b = game["choices"][str(first)], game["choices"][str(second)]
            wins_against = {"rock": "scissors", "paper": "rock", "scissors": "paper"}
            winner = None if a == b else first if wins_against[a] == b else second
            finish(game, winner, f"{a} vs {b}")
        return "Reveal recorded."
    raise UserError("Use commit HASH or reveal CHOICE SALT. Use a private random salt of 16+ characters.")


def play(game, player, value):
    if game["status"] != "active" or player not in game["players"]:
        raise UserError("This move is unavailable.")
    kind = game["kind"]
    if kind == "rps":
        return rps_move(game, player, value)
    if player != game["players"][game["turn"]]:
        raise UserError("It is the other player's turn.")
    reply = ""
    guess = value.lower().strip()
    if kind in ("ttt", "connect4"):
        maximum = 9 if kind == "ttt" else 7
        if len(guess) != 1 or not guess.isascii() or not guess.isdecimal() or not 1 <= int(guess) <= maximum:
            raise UserError(f"Choose a position from 1 to {maximum}.")
        board = list(game["board"])
        pos = int(guess) - 1
        if kind == "connect4":
            pos = next((pos + row * 7 for row in range(5, -1, -1) if board[pos + row * 7] == "."), -1)
        if pos < 0 or board[pos] != ".":
            raise UserError("This position is occupied.")
        board[pos] = "X" if game["turn"] == 0 else "O"
        game["board"] = "".join(board)
        if has_line(board, pos, 3 if kind == "ttt" else 7, 3 if kind == "ttt" else 6,
                    3 if kind == "ttt" else 4):
            finish(game, player)
        elif "." not in board:
            finish(game)
    elif kind == "hangman":
        if not re.fullmatch("[a-z]", guess) or guess in game["guesses"]:
            raise UserError("Guess one unused English letter.")
        game["guesses"].append(guess)
        if guess not in game["answer"]:
            game["misses"] += 1
        if all(letter in game["guesses"] for letter in game["answer"]):
            finish(game, player)
        elif game["misses"] >= 6:
            finish(game)
    elif kind == "wordguess":
        if not re.fullmatch("[a-z]{2,20}", guess) or guess in game["guesses"]:
            raise UserError("Guess a new English word.")
        game["guesses"].append(guess)
        if guess == game["answer"]:
            finish(game, player)
        else:
            reply = f"Shared distinct letters: {len(set(guess) & set(game['answer']))}."
            if len(game["guesses"]) >= 12:
                finish(game)
    elif kind == "numberguess":
        if (not guess.isascii() or not guess.isdecimal() or len(guess) > 3
                or not game["low"] <= int(guess) <= game["high"]):
            raise UserError("Guess a number within the displayed interval.")
        number = int(guess)
        game["guesses"] += 1
        if number == game["answer"]:
            finish(game, player)
        elif number < game["answer"]:
            game["low"] = number + 1
            reply = "Higher."
        else:
            game["high"] = number - 1
            reply = "Lower."
    else:
        if not guess or len(guess) > 150:
            raise UserError("Enter a short answer.")
        options = game.get("options", ())
        if options and guess in ("1", "2", "3", "4"):
            guess = options[int(guess) - 1]
        elif options:
            guess = guess.removeprefix("text ")
        game["guesses"] += 1
        if answer_key(guess) in {answer_key(answer) for answer in game["answer"]}:
            finish(game, player)
        elif game["guesses"] >= 6:
            finish(game)
        else:
            reply = "Incorrect."
    game["turn"] = 1 - game["turn"]
    return reply


def render(game, ui, notice=""):
    kind, status = game["kind"], game["status"]
    key = game["id"]
    names = game.get("names", ["First player", "Second player"])
    mode = " · ".join(game[field].title() for field in ("category", "difficulty") if game.get(field))
    credit = italic(game["credit"]) if game.get("credit") else None
    title = lines(ui.heading(KINDS[kind]), ui.row("Game", key, mono=True), italic(mode) if mode else None)
    players = join(names[0], "  ·  ", names[1])
    if status == "invited":
        return paragraphs(title, players, lines(
            ui.status("queued", "Waiting for " + names[1]), ui.command("gameaccept", key),
        ), credit)
    board_view = None
    if "board" in game:
        width = 3 if kind == "ttt" else 7
        board = game["board"]
        rows = ["1 2 3 4 5 6 7"] if width == 7 else []
        if width == 3:
            board = "".join(str(index) if cell == "." else cell
                            for index, cell in enumerate(board, 1))
        rows.extend(" ".join(board[index:index + width]).replace(".", "·")
                    for index in range(0, len(board), width))
        board_view = pre("\n".join(rows))
        players = join(code("X"), " ", names[0], "  ·  ", code("O"), " ", names[1])
    if status == "done":
        winner = game["winner"]
        result = (ui.status("success", f"{names[game['players'].index(winner)]} wins")
                  if winner else ui.status("idle", "Game ended without a winner"))
        details = [italic(game["reason"])] if game.get("reason") not in {None, "finished"} else []
        if kind in {"hangman", "wordguess", "numberguess"}:
            details.append(ui.row("Answer", game["answer"]))
        elif kind == "trivia":
            details.append(ui.row("Answer", game["answer"][0]))
        if game.get("proof"):
            details.extend([ui.row("Host commitment", game["commits"][str(game["players"][0])]),
                            ui.row("Host reveal", game["proof"])])
        activity = lines(result, *details)
    elif kind == "rps" and game.get("rps_mode") == "simple":
        if game.get("owner_choice") and not game.get("rps_pending"):
            activity = lines(ui.status("active", "Host choice locked"),
                             ui.row("Commitment", game["commits"][str(game["players"][0])]),
                             ui.command("move", f"{key} rock|paper|scissors"))
        else:
            activity = lines(ui.status("queued", "Waiting for host to lock a choice privately"),
                             italic("Host: use the rpspick command in Saved Messages."))
    elif kind == "rps":
        step = "reveal CHOICE SALT" if len(game["commits"]) == 2 else "commit HASH"
        activity = lines(
            ui.status("active", "Reveal phase" if len(game["commits"]) == 2 else "Commit phase"),
            ui.row("Choices", f"{len(game['commits'])}/2 committed · {len(game['choices'])}/2 revealed"),
            ui.command("move", f"{key} {step}"),
        )
    else:
        prompt = None
        move = {"ttt": "SQUARE", "connect4": "COLUMN"}.get(kind, "GUESS")
        if kind == "hangman":
            board_view = pre(" ".join(letter if letter in game["guesses"] else "_"
                                      for letter in game["answer"]))
            prompt = lines(ui.row("Misses", f"{game['misses']}/6"),
                           ui.row("Used", " ".join(game["guesses"]) or "None"))
            move = "LETTER"
        elif kind == "wordguess":
            prompt = ui.row("Word", f"{len(game['answer'])} letters · {len(game['guesses'])}/12 guesses")
        elif kind == "numberguess":
            prompt = ui.row("Range", f"{game['low']}–{game['high']}")
        elif kind == "trivia":
            prompt = quote(game["question"])
            if options := game.get("options"):
                prompt = paragraphs(prompt, lines(*(
                    join(code(index), "  ", answer) for index, answer in enumerate(options, 1)
                )))
                move = "NUMBER OR ANSWER"
        activity = lines(ui.status("active", f"Turn · {names[game['turn']]}"), prompt,
                         ui.command("move", f"{key} {move}"))
    return paragraphs(title, players, board_view, italic(notice) if notice else None, activity, credit)


def scoped(game, event):
    return bool(game and game["chat"] == event.chat_id and event.sender_id in game["players"])


def install(app, puzzle_for=None):
    add = app.registry.add

    def save(game):
        app.db.set("game." + game["id"], game)

    def lookup(event, key):
        if not re.fullmatch("[a-f0-9]{8}", key):
            return None
        game = app.db.get("game." + key)
        if not scoped(game, event):
            return None
        if game["status"] != "done" and time.time() > game["until"]:
            finish(game, reason="Timed out")
            save(game)
        return game

    def check_slot(key, sender):
        index = app.db.get(key, [])
        active = [record for record in (app.db.get("game." + value) for value in index)
                  if record and record["status"] != "done" and record["until"] > time.time()]
        if len(active) >= 4 or any(sender in record["players"] for record in active):
            raise UserError("Finish the existing challenge with this player first.")
        return index

    async def challenge(event, query, kind):
        if (query and kind not in PUZZLE_GAMES) or not event.is_reply or event.chat_id == app.owner:
            raise UserError("Reply to another player's message in a private or approved game chat.")
        msg = await event.get_reply_message()
        if not msg or msg.fwd_from or msg.via_bot_id:
            raise UserError("Reply to a message personally sent by the invited player.")
        sender = await msg.get_sender()
        if (not isinstance(sender, User) or sender.bot or sender.deleted
                or sender.id == app.owner or sender.id != msg.sender_id):
            raise UserError("Invite a real person in this chat.")
        key = f"game.chat.{event.chat_id}"
        index = check_slot(key, sender.id)
        puzzle = None
        if kind in PUZZLE_GAMES:
            if not puzzle_for:
                raise UserError("The content providers are unavailable.")
            puzzle = await puzzle_for(kind, query)
            index = check_slot(key, sender.id)
        ttl = app.db.get("game_timeout", app.config.integer("GAME_TIMEOUT_MINUTES", 30, 1, 1440)) * 60
        game = new_game(kind, event.chat_id, app.owner, sender.id, ttl, puzzle)
        game["names"] = [
            shorten(" ".join(app.owner_name.split()), 48),
            shorten(" ".join((sender.first_name or "Guest").split()), 48),
        ]
        save(game)
        app.db.set(key, [game["id"], *index[:199]])
        await app.reply(event, render(game, app.ui))

    async def accept(event, query):
        game = lookup(event, query)
        if not game or game["players"][1] != event.sender_id:
            return
        if game["status"] == "invited":
            game.update(status="active", until=time.time() + game["ttl"])
            save(game)
            await app.reply(event, render(game, app.ui))

    async def move(event, query):
        key, _, value = query.partition(" ")
        game = lookup(event, key)
        if not game:
            return
        if key in picking:
            raise UserError("The host choice is being locked. Try again shortly.")
        if game["status"] == "done":
            await app.reply(event, render(game, app.ui))
            return
        message = play(game, event.sender_id, value)
        game["until"] = time.time() + game["ttl"]
        save(game)
        await app.reply(event, render(game, app.ui, message))

    async def resign(event, query):
        game = lookup(event, query)
        if not game or game["status"] not in {"active", "invited"}:
            return
        opponent = next(player for player in game["players"] if player != event.sender_id)
        finish(game, opponent if game["status"] == "active" else None, "Resigned")
        save(game)
        await app.reply(event, render(game, app.ui))

    picking = set()

    async def private_pick(event, query):
        if event.chat_id != app.owner:
            raise UserError("Lock your choice in Saved Messages only.")
        key, _, choice = query.partition(" ")
        choice = choice.strip().casefold()
        if not re.fullmatch("[a-f0-9]{8}", key) or choice not in {"rock", "paper", "scissors"}:
            raise UserError("Use rpspick ID rock, paper or scissors.")
        game = app.db.get("game." + key)
        if (not game or game["kind"] != "rps" or game["players"][0] != app.owner
                or game["status"] != "active" or game["until"] < time.time()
                or game.get("rps_mode") != "simple" or key in picking
                or (game["commits"] and not game.get("rps_pending"))):
            raise UserError("This game cannot accept a private choice.")
        if game.get("rps_pending"):
            if game["owner_choice"] != choice:
                raise UserError("Retry publishing the original choice to keep the same commitment.")
        else:
            salt = secrets.token_urlsafe(24)
            game.update(owner_choice=choice, owner_salt=salt, rps_pending=True)
            game["commits"][str(app.owner)] = commitment(key, choice, salt)
            save(game)
        # A failed or interrupted send can retry the original public commitment.
        content, mode = wire(render(game | {"rps_pending": False}, app.ui))
        picking.add(key)
        try:
            await app.telegram(app.client.send_message, game["chat"], content,
                               parse_mode=mode, link_preview=False)
            current = app.db.get("game." + key)
            if (current["status"] != "active" or current["until"] < time.time()
                    or current["commits"] != game["commits"] or not current.get("rps_pending")):
                raise UserError("The game changed before the choice was locked.")
            current.update(rps_pending=False, until=time.time() + current["ttl"])
            save(current)
        finally:
            picking.discard(key)
        await app.reply(event, "Choice locked. Your opponent can now play.")

    async def listing(event, _):
        ui = app.ui
        await app.reply(event, paragraphs(
            ui.heading("Play together"),
            italic("Reply to a friend with a game command to invite them."),
            lines(*(ui.command_row(kind, name) for kind, name in KINDS.items())),
            ui.section("Game controls", lines(ui.command("gameaccept", "ID"),
                                             ui.command("move", "ID GUESS"), ui.command("resign", "ID"))),
            italic("Rock-paper-scissors: host locks a choice privately, then the guest plays. "
                   "The host commitment is revealed at the end."),
        ))

    async def scoreboard(event, _):
        summary = {}
        names = {}
        for key in app.db.get(f"game.chat.{event.chat_id}", []):
            game = app.db.get("game." + key)
            if game and game["status"] == "done" and game["winner"]:
                winner = game["winner"]
                summary[winner] = summary.get(winner, 0) + 1
                if game.get("names") and winner not in names:
                    names[winner] = game["names"][game["players"].index(winner)]
        ui = app.ui
        rows = [ui.row(names.get(player, "Host" if player == app.owner else f"Player {player}"),
                       f"{wins} win{'s' if wins != 1 else ''}")
                for player, wins in sorted(summary.items(), key=lambda item: item[1], reverse=True)]
        await app.reply(event, paragraphs(ui.heading("Scoreboard"),
                                          lines(*rows[:20]) if rows else "No wins recorded in this chat."))

    for kind in KINDS:
        async def begin(event, query, kind=kind):
            await challenge(event, query, kind)
        filters = ("[CATEGORY] [DIFFICULTY] " if kind == "trivia" else
                   "[CATEGORY] [DIFFICULTY] " if kind in PUZZLE_GAMES else "")
        add(kind, "games", filters + "(reply to player)", "Invite a second player.", begin,
            permission="game_owner")
    add("rpspick", "games", "ID (rock | paper | scissors)",
        "Lock your RPS choice in Saved Messages.", private_pick)
    add("games", "games", "", "Show two-player games and controls.", listing, permission="game_owner")
    add("scoreboard", "games", "", "Show wins from recent games in this chat.", scoreboard,
        permission="game_owner")
    add("gameaccept", "games", "ID", "Accept your invitation.", accept, permission="player")
    add("move", "games", "ID (MOVE | text ANSWER | commit HASH | reveal CHOICE SALT)",
        "Play your turn.", move, permission="player", details=(
            ("MOVE", "Use the board position, column, guess, trivia answer or choice for your game."),
            ("text ANSWER", "In multiple-choice trivia, use this to enter a literal answer such as 3."),
            ("commit HASH", "In manual RPS, submit a SHA-256 hash of ID:choice:salt."),
            ("reveal CHOICE SALT", "In manual RPS, reveal after both commitments are recorded."),
        ))
    add("resign", "games", "ID", "Exit your game.", resign, permission="player")
