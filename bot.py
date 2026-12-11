"""BW GM — бот набора состава на капт.  Developed by Narek."""
import asyncio, io, os, re, sqlite3, time
import datetime as dt
from pathlib import Path
from zoneinfo import ZoneInfo

import discord
from discord import app_commands
from discord.ext import tasks
from poster import render_poster

try:                                   # локально настройки можно держать в .env, на хостинге это не нужно
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# Bothost передаёт токен из поля «Токен бота» в одной из этих переменных
TOKEN = next((os.environ[k].strip() for k in
              ("DISCORD_TOKEN", "DISCORD_BOT_TOKEN", "BOT_TOKEN", "TOKEN")
              if os.environ.get(k, "").strip()), None)
if not TOKEN:
    raise SystemExit("Не найден токен бота: впиши его в поле «Токен бота» на Bothost или в переменную DISCORD_TOKEN.")
try:
    GUILD_ID = int(os.getenv("GUILD_ID") or 0)  # необязательно: команда появится на сервере сразу
except ValueError as exc:
    raise SystemExit("GUILD_ID должен быть числовым ID Discord-сервера.") from exc
SQUAD = os.getenv("SQUAD_NAME", "Napakoe")
CREDIT = "Developed by Narek"
SUB = f"\n-# {CREDIT}"            # подпись мелким шрифтом в самом низу текстовых сообщений
MSK = ZoneInfo("Europe/Moscow")
TIME_CHANNEL_ID = 1553709014137839646
SOSTAV_CHANNEL_ID = 1465745240014061834
WIN_LOOSE_CHANNEL_ID = 1552418044767371314
CREATE_ROLE_ID = 1465651731974193266

REMIND_AT = (3, 2, 1, 0)          # за сколько минут до начала бот тегает состав («Заход»); 0 = в момент начала
RECRUIT_EVERY = 180               # секунд между повторными постами с @everyone, пока идёт набор
MAPS = {"lsp": ("ЛСП", 6, 15), "svalka": ("Свалка", 10, 30)}          # название, мин, макс игроков
ARROW_HOURS = {"weekday": (14, 23), "weekend": (12, 23)}              # когда разрешены стрелы (МСК, 23:00 включительно)
SPLIT = {}                        # свои исключения [ДРГ, ЛЕС], например SPLIT[9] = [5, 4]
POS = {"drg": "ДРГ", "les": "ЛЕС", "all": "Состав", "res": "Запас"}
HERE = Path(__file__).parent
# На BotHost постоянные данные обычно размещаются в /app/data.
# Локально используем папку рядом с bot.py; DATA_DIR позволяет задать путь вручную.
_default_data_dir = Path("/app/data") if Path("/app").exists() else HERE / "data"
DATA_DIR = Path(os.getenv("DATA_DIR") or _default_data_dir)
DATA_DIR.mkdir(parents=True, exist_ok=True)
PING = discord.AllowedMentions(everyone=True, users=True)

# ───────────────────────── база ─────────────────────────
db = sqlite3.connect(DATA_DIR / "capts.db", timeout=30)
db.row_factory = sqlite3.Row
db.execute("PRAGMA journal_mode=WAL")
db.execute("PRAGMA busy_timeout=30000")
db.executescript("""
CREATE TABLE IF NOT EXISTS capts(
  id INTEGER PRIMARY KEY AUTOINCREMENT, channel_id INT, message_id INT, creator_id INT,
  server INT, time TEXT, start_ts INT, map TEXT, sj INT, hill INT, cnt INT,
  reserve INT DEFAULT 0, status TEXT DEFAULT 'open', next_ping INT, reminded INT DEFAULT 0,
  final_message_id INT, result_prompt_id INT, result_status TEXT DEFAULT 'pending');
CREATE TABLE IF NOT EXISTS members(
  capt_id INT, user_id INT, name TEXT, pos TEXT,
  PRIMARY KEY(capt_id, user_id));
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS capt_results(
  capt_id INT PRIMARY KEY, server INT, kills TEXT, stack TEXT, outcome TEXT,
  submitted_by INT, submitted_at INT, result_day TEXT);
CREATE TABLE IF NOT EXISTS daily_summaries(day TEXT PRIMARY KEY, sent_at INT);
CREATE TABLE IF NOT EXISTS help_entries(
  server INT PRIMARY KEY, organization TEXT NOT NULL, ld TEXT, deputy TEXT, assistant TEXT,
  updated_by INT, updated_at INT);
""")

def ensure_column(table, column, declaration):
    existing = {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}
    if column not in existing:
        db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {declaration}")

# Миграции для баз, созданных предыдущими версиями бота.
ensure_column("members", "pos", "TEXT")
ensure_column("capts", "message_id", "INT")
ensure_column("capts", "reserve", "INT DEFAULT 0")
ensure_column("capts", "status", "TEXT DEFAULT 'open'")
ensure_column("capts", "next_ping", "INT DEFAULT 0")
ensure_column("capts", "reminded", "INT DEFAULT 0")
ensure_column("capts", "final_message_id", "INT")
ensure_column("capts", "result_prompt_id", "INT")
ensure_column("capts", "result_status", "TEXT DEFAULT 'pending'")
db.execute("UPDATE members SET pos='drg' WHERE pos IS NULL")
db.execute("UPDATE capts SET reserve=0 WHERE reserve IS NULL")
db.execute("UPDATE capts SET status='open' WHERE status IS NULL")
db.execute("UPDATE capts SET reminded=0 WHERE reminded IS NULL")
db.commit()


def quotas(n):
    return SPLIT.get(n) or (n >> 1, n - (n >> 1))


def members(cid):
    return db.execute("SELECT user_id, name, pos FROM members WHERE capt_id=? ORDER BY rowid", (cid,)).fetchall()


def groups(ms):
    return {p: [m for m in ms if m["pos"] == p] for p in POS}


def is_svalka(c):
    return c["map"] == "svalka"


def has_free(c, g):
    if is_svalka(c):
        return len(g["all"]) < c["cnt"] or len(g["res"]) < c["reserve"]
    a, b = quotas(c["cnt"])
    return len(g["drg"]) < a or len(g["les"]) < b or len(g["res"]) < c["reserve"]


def capt_by_id(cid):
    return db.execute("SELECT * FROM capts WHERE id=?", (cid,)).fetchone()


def capt_of(i):
    return db.execute("SELECT * FROM capts WHERE message_id=? AND status IN ('open','closed')",
                      (i.message.id,)).fetchone()


def promote_db(cid, pos):
    """Освободилось место в основе: первый из запаса встаёт на него. Возвращает его id."""
    res = groups(members(cid))["res"]
    if not res:
        return None
    with db:
        db.execute("UPDATE members SET pos=? WHERE capt_id=? AND user_id=?", (pos, cid, res[0]["user_id"]))
    return res[0]["user_id"]


# ───────────────────────── постер ─────────────────────────


async def build(c):
    g = groups(members(c["id"]))
    names = lambda p: [m["name"] for m in g[p]]
    png = await asyncio.to_thread(render_poster, dict(
        server=c["server"], time=c["time"], map=MAPS[c["map"]][0], sj=bool(c["sj"]), hill=bool(c["hill"]),
        squad=SQUAD, count=c["cnt"], drg=names("drg"), les=names("les"), all=names("all"),
        reserve=names("res"), credit=CREDIT))
    fn = f"sostav_{c['id']}_{int(time.time())}.png"      # уникальное имя, чтобы Discord не показал кэш
    embed = discord.Embed(color=0xE10600)
    embed.set_image(url=f"attachment://{fn}")
    embed.set_footer(text=CREDIT)
    return embed, discord.File(io.BytesIO(png), filename=fn), CaptView(c, g)


async def push(msg, cid):
    embed, file, view = await build(capt_by_id(cid))
    await msg.edit(embed=embed, attachments=[file], view=view)


# ───────────────────────── кнопки ─────────────────────────
def is_leader(i, c):
    """Создатель капта или администратор."""
    return i.user.id == c["creator_id"] or i.user.guild_permissions.administrator


async def take(i, pos):
    c = capt_of(i)
    if not c or c["status"] != "open":
        return await i.response.send_message("Набор закрыт.", ephemeral=True)
    g = groups(members(c["id"]))
    a, b = quotas(c["cnt"])
    cap = ({"all": c["cnt"], "res": c["reserve"]} if is_svalka(c)
           else {"drg": a, "les": b, "res": c["reserve"]})[pos]
    mine = next((m for lst in g.values() for m in lst if m["user_id"] == i.user.id), None)
    if mine and mine["pos"] == pos:
        return await i.response.send_message(f"Ты уже в списке: {POS[pos]}.", ephemeral=True)
    if len(g[pos]) >= cap:
        return await i.response.send_message(f"В {POS[pos]} мест нет.", ephemeral=True)
    with db:
        if mine:                                          # смена позиции = встаёшь в конец новой
            db.execute("DELETE FROM members WHERE capt_id=? AND user_id=?", (c["id"], i.user.id))
        db.execute(
            "INSERT INTO members(capt_id,user_id,name,pos) VALUES(?,?,?,?)",
            (c["id"], i.user.id, i.user.display_name, pos)
        )
    up = promote_db(c["id"], mine["pos"]) if mine and mine["pos"] != "res" else None
    await i.response.defer()
    await push(i.message, c["id"])
    if up:
        await i.channel.send(f"<@{up}> — освободилось место в {POS[mine['pos']]}, ты в основном составе!" + SUB,
                             allowed_mentions=PING)


class CaptView(discord.ui.View):
    def __init__(self, c=None, g=None):
        super().__init__(timeout=None)
        if c is None:                                     # «пустой» экземпляр для регистрации после перезапуска
            return
        a, b = quotas(c["cnt"])
        opened = c["status"] == "open"
        if is_svalka(c):
            self.remove_item(self.btn_drg)
            self.remove_item(self.btn_les)
            self.btn_all.label = f"Состав {len(g['all'])}/{c['cnt']}"
            self.btn_all.disabled = not opened or len(g["all"]) >= c["cnt"]
        else:
            self.remove_item(self.btn_all)
            self.btn_drg.label, self.btn_drg.disabled = f"ДРГ {len(g['drg'])}/{a}", not opened or len(g["drg"]) >= a
            self.btn_les.label, self.btn_les.disabled = f"ЛЕС {len(g['les'])}/{b}", not opened or len(g["les"]) >= b
        if c["reserve"]:
            self.btn_res.label = f"Запас {len(g['res'])}/{c['reserve']}"
            self.btn_res.disabled = not opened or len(g["res"]) >= c["reserve"]
        else:
            self.remove_item(self.btn_res)
        self.btn_close.disabled = not opened

    @discord.ui.button(label="ДРГ", style=discord.ButtonStyle.danger, custom_id="capt:drg", row=0)
    async def btn_drg(self, i: discord.Interaction, b):
        await take(i, "drg")

    @discord.ui.button(label="ЛЕС", style=discord.ButtonStyle.danger, custom_id="capt:les", row=0)
    async def btn_les(self, i: discord.Interaction, b):
        await take(i, "les")

    @discord.ui.button(label="Состав", style=discord.ButtonStyle.success, custom_id="capt:all", row=0)
    async def btn_all(self, i: discord.Interaction, b):
        await take(i, "all")

    @discord.ui.button(label="Запас", style=discord.ButtonStyle.secondary, custom_id="capt:res", row=0)
    async def btn_res(self, i: discord.Interaction, b):
        await take(i, "res")

    @discord.ui.button(label="Выйти", style=discord.ButtonStyle.secondary, custom_id="capt:leave", row=0)
    async def btn_leave(self, i: discord.Interaction, b):
        c = capt_of(i)
        if not c:
            return await i.response.send_message("Капт уже закрыт.", ephemeral=True)
        mine = next((m for m in members(c["id"]) if m["user_id"] == i.user.id), None)
        if not mine:
            return await i.response.send_message("Тебя нет в списке.", ephemeral=True)
        with db:
            db.execute("DELETE FROM members WHERE capt_id=? AND user_id=?", (c["id"], i.user.id))
        up = promote_db(c["id"], mine["pos"]) if mine["pos"] != "res" else None
        await i.response.defer()
        await push(i.message, c["id"])
        if up:
            await i.channel.send(f"<@{up}> — освободилось место в {POS[mine['pos']]}, ты в основном составе!" + SUB,
                                 allowed_mentions=PING)

    @discord.ui.button(label="Закрыть набор", style=discord.ButtonStyle.secondary, custom_id="capt:close", row=1)
    async def btn_close(self, i: discord.Interaction, b):
        c = capt_of(i)
        if not c or not is_leader(i, c):
            return await i.response.send_message("Только создатель капта или админ.", ephemeral=True)
        with db:
            db.execute("UPDATE capts SET status='closed' WHERE id=?", (c["id"],))
        await i.response.defer()
        await push(i.message, c["id"])

    @discord.ui.button(label="Отменить капт", style=discord.ButtonStyle.secondary, custom_id="capt:cancel", row=1)
    async def btn_cancel(self, i: discord.Interaction, b):
        c = capt_of(i)
        if not c or not is_leader(i, c):
            return await i.response.send_message("Только создатель капта или админ.", ephemeral=True)
        with db:
            db.execute("UPDATE capts SET status='cancelled' WHERE id=?", (c["id"],))
        await i.response.defer()
        await i.message.delete()


# ───────────────────────── бот и команда ─────────────────────────
class Bot(discord.Client):
    def __init__(self):
        super().__init__(intents=discord.Intents.default(), activity=discord.Game(CREDIT))
        self.tree = app_commands.CommandTree(self)

    async def setup_hook(self):
        self.add_view(CaptView())                         # кнопки живут после перезапуска
        self.add_view(HelpPanel())
        for row in db.execute("SELECT id FROM capts WHERE status='done' AND result_prompt_id IS NOT NULL AND result_status='pending'"):
            self.add_view(ResultView(row["id"]))
        if GUILD_ID:
            g = discord.Object(GUILD_ID)
            self.tree.copy_global_to(guild=g)
            await self.tree.sync(guild=g)
        else:
            await self.tree.sync()
        tick.start()

    async def on_ready(self):
        print(f"Бот {self.user} запущен. {CREDIT}", flush=True)


bot = Bot()
YN = [app_commands.Choice(name="да", value=1), app_commands.Choice(name="нет", value=0)]
MAPCH = [app_commands.Choice(name=v[0], value=k) for k, v in MAPS.items()]


def check_time(s):
    """Возвращает (datetime, None) или (None, текст ошибки). Только сегодня и только в окне стрел."""
    m = re.fullmatch(r"(\d{1,2})[:.](\d{2})", s.strip())
    if not m or int(m[1]) > 23 or int(m[2]) > 59:
        return None, "Время нужно в формате 19:00 (МСК)."
    now = dt.datetime.now(MSK)
    t = now.replace(hour=int(m[1]), minute=int(m[2]), second=0, microsecond=0)
    if t <= now:
        return None, "Это время уже прошло: капт ставится только на сегодня."
    weekend = t.weekday() >= 5
    lo, hi = ARROW_HOURS["weekend" if weekend else "weekday"]
    if not lo * 60 <= t.hour * 60 + t.minute <= hi * 60:
        return None, (f"Сегодня ({'выходной' if weekend else 'будний день'}) стрелы разрешены "
                      f"с {lo}:00 до {hi}:00 МСК.")
    return t, None


@bot.tree.command(name="состав", description="Собрать состав на капт")
@app_commands.rename(server="сервер", when="время", players="игроков", sj="сж", hill="хилл", mp="карта",
                     reserve="запас")
@app_commands.describe(server="Номер сервера", when="Время по МСК, например 19:00",
                       players="Игроков с каждой стороны (ЛСП 6–15, Свалка 10–30)",
                       sj="Страховка жизни", hill="Хилл", mp="Карта", reserve="Мест в запасе (0–2)")
@app_commands.choices(sj=YN, hill=YN, mp=MAPCH)
@app_commands.guild_only()
async def sostav(i: discord.Interaction, server: app_commands.Range[int, 1, 999], when: str,
                 players: app_commands.Range[int, 6, 30], sj: app_commands.Choice[int],
                 hill: app_commands.Choice[int], mp: app_commands.Choice[str],
                 reserve: app_commands.Range[int, 0, 2] = 0):
    if not can_manage(i):
        return await i.response.send_message("Создавать капты может роль управления составом или администратор.", ephemeral=True)
    name, lo, hi = MAPS[mp.value]
    if not lo <= players <= hi:
        return await i.response.send_message(f"На карте {name} можно от {lo} до {hi} игроков.", ephemeral=True)
    t, err = check_time(when)
    if err:
        return await i.response.send_message(err, ephemeral=True)
    await i.response.defer(ephemeral=True)
    with db:
        cur = db.execute(
            "INSERT INTO capts(channel_id,creator_id,server,time,start_ts,map,sj,hill,cnt,reserve,next_ping) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (i.channel.id, i.user.id, server, t.strftime("%H:%M"), int(t.timestamp()), mp.value,
             sj.value, hill.value, players, reserve, int(time.time()) + RECRUIT_EVERY))
    # Набор с панелью публикуется в канале вызова команды.
    embed, file, view = await build(capt_by_id(cur.lastrowid))
    msg = await i.channel.send("@everyone", embed=embed, file=file, view=view, allowed_mentions=PING)
    # В канале TIME — только одна текстовая строка, без embed, файлов и кнопок.
    time_channel = bot.get_channel(TIME_CHANNEL_ID) or await bot.fetch_channel(TIME_CHANNEL_ID)
    time_msg = await time_channel.send(f"{server} | {t:%H:%M}")
    with db:
        db.execute("UPDATE capts SET message_id=? WHERE id=?", (msg.id, cur.lastrowid))
    await i.followup.send(
        f"Набор создан в этом чате. В <#{TIME_CHANNEL_ID}> добавлена строка `{server} | {t:%H:%M}`.",
        ephemeral=True
    )


# ───────────────────────── результаты и help-лист ─────────────────────────
def get_setting(key):
    row = db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row[0] if row else None


def set_setting(key, value):
    with db:
        db.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))


def can_manage(i):
    return bool(i.user.guild_permissions.administrator or any(r.id == CREATE_ROLE_ID for r in getattr(i.user, "roles", [])))


def clean_tag(value):
    value = (value or "").strip()
    if not value:
        return "—"
    m = re.fullmatch(r"<?@?(\d{15,22})>?", value)
    return f"<@{m.group(1)}>" if m else value[:100]


class ResultModal(discord.ui.Modal):
    def __init__(self, capt_id):
        super().__init__(title=f"Результат капта #{capt_id}")
        self.capt_id = capt_id
        self.kills = discord.ui.TextInput(label="КИЛЫ (например 1/6)", placeholder="1/6", max_length=20)
        self.stack = discord.ui.TextInput(label="СТАК (Wordsize / Rwng / другое)", placeholder="Wordsize", max_length=100)
        self.outcome = discord.ui.TextInput(label="ВИН / ЛУЗ", placeholder="WIN или LOOSE", max_length=10)
        self.add_item(self.kills)
        self.add_item(self.stack)
        self.add_item(self.outcome)

    async def on_submit(self, interaction: discord.Interaction):
        c = capt_by_id(self.capt_id)
        if not c:
            return await interaction.response.send_message("Капт не найден.", ephemeral=True)
        raw = self.outcome.value.strip().casefold()
        if raw in ("win", "вин", "победа"):
            outcome = "WIN"
        elif raw in ("loose", "lose", "loss", "луз", "поражение"):
            outcome = "LOOSE"
        else:
            return await interaction.response.send_message("Укажи результат: WIN или LOOSE.", ephemeral=True)
        kills = self.kills.value.strip()
        if not re.fullmatch(r"\d{1,3}\s*/\s*\d{1,3}", kills):
            return await interaction.response.send_message("Килы укажи в формате 1/6.", ephemeral=True)
        now = int(time.time())
        day = dt.datetime.fromtimestamp(now, MSK).date().isoformat()
        with db:
            db.execute("INSERT OR REPLACE INTO capt_results(capt_id,server,kills,stack,outcome,submitted_by,submitted_at,result_day) VALUES(?,?,?,?,?,?,?,?)",
                       (self.capt_id, c["server"], kills, self.stack.value.strip(), outcome, interaction.user.id, now, day))
            db.execute("UPDATE capts SET result_status='submitted' WHERE id=?", (self.capt_id,))
        out_ch = bot.get_channel(WIN_LOOSE_CHANNEL_ID) or await bot.fetch_channel(WIN_LOOSE_CHANNEL_ID)
        embed = discord.Embed(title=f"Итог капта · сервер {c['server']}", color=0x2ECC71 if outcome == "WIN" else 0xE74C3C)
        embed.add_field(name="Килы", value=kills, inline=True)
        embed.add_field(name="Стак", value=self.stack.value.strip() or "—", inline=True)
        embed.add_field(name="Результат", value=outcome, inline=True)
        embed.add_field(name="Отправил", value=interaction.user.mention, inline=False)
        embed.set_footer(text=f"Капт #{self.capt_id} · {CREDIT}")
        await out_ch.send(embed=embed)
        await interaction.response.send_message(f"Результат отправлен в <#{WIN_LOOSE_CHANNEL_ID}>.", ephemeral=True)


class ResultView(discord.ui.View):
    def __init__(self, capt_id):
        super().__init__(timeout=None)
        self.capt_id = capt_id
        button = discord.ui.Button(label="Заполнить результат", style=discord.ButtonStyle.success,
                                   custom_id=f"capt_result:{capt_id}")
        async def callback(interaction: discord.Interaction):
            await interaction.response.send_modal(ResultModal(capt_id))
        button.callback = callback
        self.add_item(button)


class HelpAddModal(discord.ui.Modal, title="Добавить сервер в help-лист"):
    server = discord.ui.TextInput(label="Номер сервера", placeholder="08", max_length=3)
    organization = discord.ui.TextInput(label="Организация", placeholder="Orex / Kavkaz / название ОПГ", max_length=50)
    ld = discord.ui.TextInput(label="ЛД — упоминание или ID", required=False, max_length=30)
    deputy = discord.ui.TextInput(label="ЗАМ — упоминание или ID", required=False, max_length=30)
    assistant = discord.ui.TextInput(label="ОСТ — упоминание или ID", required=False, max_length=30)

    async def on_submit(self, interaction: discord.Interaction):
        if not can_manage(interaction):
            return await interaction.response.send_message("Недостаточно прав.", ephemeral=True)
        try:
            server_num = int(self.server.value.strip())
            if not 1 <= server_num <= 38:
                raise ValueError
        except ValueError:
            return await interaction.response.send_message("Номер сервера должен быть от 1 до 38.", ephemeral=True)
        with db:
            db.execute("INSERT INTO help_entries(server,organization,ld,deputy,assistant,updated_by,updated_at) VALUES(?,?,?,?,?,?,?) "
                       "ON CONFLICT(server) DO UPDATE SET organization=excluded.organization,ld=excluded.ld,deputy=excluded.deputy,assistant=excluded.assistant,updated_by=excluded.updated_by,updated_at=excluded.updated_at",
                       (server_num, self.organization.value.strip(), clean_tag(self.ld.value), clean_tag(self.deputy.value), clean_tag(self.assistant.value), interaction.user.id, int(time.time())))
        await interaction.response.send_message(f"Сервер {server_num:02d} добавлен/обновлён в help-листе.", ephemeral=True)


class HelpRemoveModal(discord.ui.Modal, title="Убрать сервер из help-листа"):
    server = discord.ui.TextInput(label="Номер сервера", placeholder="08", max_length=3)
    async def on_submit(self, interaction: discord.Interaction):
        if not can_manage(interaction):
            return await interaction.response.send_message("Недостаточно прав.", ephemeral=True)
        try:
            num = int(self.server.value.strip())
        except ValueError:
            return await interaction.response.send_message("Номер сервера должен быть числом.", ephemeral=True)
        with db:
            cur = db.execute("DELETE FROM help_entries WHERE server=?", (num,))
        await interaction.response.send_message("Сервер удалён." if cur.rowcount else "Такого сервера нет в списке.", ephemeral=True)


def help_embed():
    rows = db.execute("SELECT * FROM help_entries ORDER BY server").fetchall()
    embed = discord.Embed(title="Help-лист · Napakoe", color=0xE10600)
    if not rows:
        embed.description = "Список пока пуст. Нажми «Добавить сервер»."
    for r in rows:
        embed.add_field(name=f"{r['server']:02d} | {r['organization']}",
                        value=f"**ЛД:** {r['ld'] or '—'}\n**ЗАМ:** {r['deputy'] or '—'}\n**ОСТ:** {r['assistant'] or '—'}", inline=True)
    embed.set_footer(text=f"Серверов в списке: {len(rows)} / 38 · {CREDIT}")
    return embed


class HelpPanel(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)
    @discord.ui.button(label="Добавить сервер", style=discord.ButtonStyle.success, custom_id="help:add")
    async def add(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not can_manage(interaction):
            return await interaction.response.send_message("Недостаточно прав.", ephemeral=True)
        await interaction.response.send_modal(HelpAddModal())
    @discord.ui.button(label="Убрать сервер", style=discord.ButtonStyle.danger, custom_id="help:remove")
    async def remove(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not can_manage(interaction):
            return await interaction.response.send_message("Недостаточно прав.", ephemeral=True)
        await interaction.response.send_modal(HelpRemoveModal())
    @discord.ui.button(label="Обновить список", style=discord.ButtonStyle.secondary, custom_id="help:refresh")
    async def refresh(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.edit_message(embed=help_embed(), view=self)


@bot.tree.command(name="help-лист", description="Опубликовать панель управления help-листом")
@app_commands.guild_only()
async def help_list_command(interaction: discord.Interaction):
    if not can_manage(interaction):
        return await interaction.response.send_message("Только роль управления составом или администратор.", ephemeral=True)
    await interaction.response.send_message(embed=help_embed(), view=HelpPanel())


@bot.tree.command(name="создать-канал-результатов", description="Создать приватный канал для заполнения итогов каптов")
@app_commands.guild_only()
async def create_results_channel(interaction: discord.Interaction):
    if not interaction.user.guild_permissions.administrator:
        return await interaction.response.send_message("Команда доступна только администраторам.", ephemeral=True)
    existing_id = int(get_setting("results_channel_id") or 0)
    if existing_id:
        existing = guild.get_channel(existing_id)
        if existing:
            return await interaction.response.send_message(f"Канал уже создан: {existing.mention}. Настрой его права доступа.", ephemeral=True)
    guild = interaction.guild
    overwrites = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False),
        interaction.user: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True),
        guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True, manage_channels=True)
    }
    channel = await guild.create_text_channel("капт-результаты", overwrites=overwrites,
                                               reason="Приватный канал для результатов каптов")
    set_setting("results_channel_id", channel.id)
    await interaction.response.send_message(f"Создан приватный канал {channel.mention}. Настрой права доступа для нужных ролей.", ephemeral=True)


# ───────────────────────── планировщик ─────────────────────────
def mention_lines(ms):
    out = []
    for pos, lst in groups(ms).items():
        if lst:
            out.append(f"**{POS[pos]}:** " + " ".join(f"<@{m['user_id']}>" for m in lst))
    return "\n".join(out)


async def repost(c, ch):
    """Новый пост с @everyone и постером, старый удаляется."""
    embed, file, view = await build(c)
    new = await ch.send("@everyone", embed=embed, file=file, view=view, allowed_mentions=PING)
    with db:
        db.execute("UPDATE capts SET message_id=? WHERE id=?", (new.id, c["id"]))
    try:
        await ch.get_partial_message(c["message_id"]).delete()
    except discord.HTTPException:
        pass


async def process(c, now):
    ms, start = members(c["id"]), c["start_ts"]
    # До начала капта напоминания и обновления набора идут в канале, где вызвали /состав.
    if c["status"] in ("open", "closed"):
        ch = bot.get_channel(c["channel_id"]) or await bot.fetch_channel(c["channel_id"])
        for k in range(c["reminded"], len(REMIND_AT)):
            m = REMIND_AT[k]
            at = start - m * 60
            if now < at:
                break
            with db:
                db.execute("UPDATE capts SET reminded=? WHERE id=?", (k + 1, c["id"]))
            if now - at <= 90 and ms:
                head = f"🔔 **ЗАХОД** через {m} мин" if m else "🔥 **ЗАХОД!** Капт начался"
                await ch.send(f"{head} · сервер {c['server']} · {c['time']} МСК\n{mention_lines(ms)}" + SUB,
                              allowed_mentions=PING)
        if now >= start:
            # Финальный состав публикуется в выделенный канал ровно по времени капта.
            dest = bot.get_channel(SOSTAV_CHANNEL_ID) or await bot.fetch_channel(SOSTAV_CHANNEL_ID)
            embed, file, _view = await build(c)
            final = await dest.send(f"**ОКОНЧАТЕЛЬНЫЙ СОСТАВ · СЕРВЕР {c['server']} | {c['time']} МСК**",
                                    embed=embed, file=file)
            with db:
                db.execute("UPDATE capts SET status='done', final_message_id=? WHERE id=?", (final.id, c["id"]))
            try:
                await ch.get_partial_message(c["message_id"]).edit(view=None)
            except discord.HTTPException:
                pass
            return
        if c["status"] == "open" and now >= (c["next_ping"] or 0):
            with db:
                db.execute("UPDATE capts SET next_ping=? WHERE id=?", (now + RECRUIT_EVERY, c["id"]))
            if start - now > 180 and has_free(c, groups(ms)):
                await repost(c, ch)
        return

    # Через 20 минут после старта бот публикует форму в приватном канале результатов.
    if c["status"] == "done" and not c["result_prompt_id"] and now >= start + 20 * 60:
        results_id = int(get_setting("results_channel_id") or 0)
        if not results_id:
            print("[results] Не задан канал: используй /создать-канал-результатов", flush=True)
            return
        rch = bot.get_channel(results_id) or await bot.fetch_channel(results_id)
        prompt = await rch.send(f"**Капт закончился · сервер {c['server']} · {c['time']} МСК**\nЗаполните результаты капта:",
                                view=ResultView(c["id"]))
        with db:
            db.execute("UPDATE capts SET result_prompt_id=? WHERE id=?", (prompt.id, c["id"]))


async def daily_summary(now):
    current = dt.datetime.fromtimestamp(now, MSK)
    if current.hour != 0 or current.minute >= 5:
        return
    day = (current.date() - dt.timedelta(days=1)).isoformat()
    if db.execute("SELECT 1 FROM daily_summaries WHERE day=?", (day,)).fetchone():
        return
    rows = db.execute("SELECT outcome, COUNT(*) AS n FROM capt_results WHERE result_day=? GROUP BY outcome", (day,)).fetchall()
    counts = {r["outcome"]: r["n"] for r in rows}
    wins, losses = counts.get("WIN", 0), counts.get("LOOSE", 0)
    channel = bot.get_channel(WIN_LOOSE_CHANNEL_ID) or await bot.fetch_channel(WIN_LOOSE_CHANNEL_ID)
    await channel.send(f"@everyone\n**ИТОГИ ДНЯ · {dt.date.fromisoformat(day).strftime('%d.%m.%Y')}**\n🏆 WIN: **{wins}**\n❌ LOOSE: **{losses}**\nВсего каптов с результатом: **{wins + losses}**",
                       allowed_mentions=PING)
    with db:
        db.execute("INSERT INTO daily_summaries(day,sent_at) VALUES(?,?)", (day, now))


@tasks.loop(seconds=10)
async def tick():
    now = int(time.time())
    for c in db.execute("SELECT * FROM capts WHERE status IN ('open','closed','done') AND result_status='pending'").fetchall():
        try:
            await process(c, now)
        except Exception as e:
            print(f"[capt {c['id']}] {type(e).__name__}: {e!r}", flush=True)
    try:
        await daily_summary(now)
    except Exception as e:
        print(f"[daily summary] {type(e).__name__}: {e!r}", flush=True)

@tick.before_loop
async def _wait():
    await bot.wait_until_ready()


@bot.tree.error
async def on_app_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    # Не оставляем пользователя без ответа при неожиданной ошибке команды.
    original = getattr(error, "original", error)
    print(f"[slash command] {type(original).__name__}: {original!r}", flush=True)
    message = "Не удалось выполнить команду. Ошибка записана в лог бота."
    try:
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await interaction.response.send_message(message, ephemeral=True)
    except discord.HTTPException:
        pass


if __name__ == "__main__":
    try:
        bot.run(TOKEN, log_handler=None)
    except KeyboardInterrupt:
        print("Бот остановлен.", flush=True)
