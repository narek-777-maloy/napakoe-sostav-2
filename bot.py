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
TOKEN = next((os.environ[k] for k in ("DISCORD_TOKEN", "DISCORD_BOT_TOKEN", "BOT_TOKEN", "TOKEN")
              if os.environ.get(k)), None)
if not TOKEN:
    raise SystemExit("Не найден токен бота: впиши его в поле «Токен бота» на Bothost или в переменную DISCORD_TOKEN.")
GUILD_ID = int(os.getenv("GUILD_ID") or 0)      # необязательно: тогда команда появится на сервере сразу
SQUAD = os.getenv("SQUAD_NAME", "Napakoe")
CREDIT = "Developed by Narek"
SUB = f"\n-# {CREDIT}"            # подпись мелким шрифтом в самом низу текстовых сообщений
MSK = ZoneInfo("Europe/Moscow")

REMIND_AT = (3, 2, 1, 0)          # за сколько минут до начала бот тегает состав («Заход»); 0 = в момент начала
RECRUIT_EVERY = 180               # секунд между повторными постами с @everyone, пока идёт набор
MAPS = {"lsp": ("ЛСП", 6, 15), "svalka": ("Свалка", 10, 30)}          # название, мин, макс игроков
ARROW_HOURS = {"weekday": (14, 23), "weekend": (12, 23)}              # когда разрешены стрелы (МСК, 23:00 включительно)
SPLIT = {}                        # свои исключения [ДРГ, ЛЕС], например SPLIT[9] = [5, 4]
POS = {"drg": "ДРГ", "les": "ЛЕС", "res": "Запас"}
HERE = Path(__file__).parent
DATA_DIR = Path(os.getenv("DATA_DIR") or HERE / "data")    # на Bothost это /app/data: папка сохраняется между обновлениями
DATA_DIR.mkdir(parents=True, exist_ok=True)
PING = discord.AllowedMentions(everyone=True, users=True)

# ───────────────────────── база ─────────────────────────
db = sqlite3.connect(DATA_DIR / "capts.db")
db.row_factory = sqlite3.Row
db.executescript("""
CREATE TABLE IF NOT EXISTS capts(
  id INTEGER PRIMARY KEY AUTOINCREMENT, channel_id INT, message_id INT, creator_id INT,
  server INT, time TEXT, start_ts INT, map TEXT, sj INT, hill INT, cnt INT,
  reserve INT DEFAULT 0, status TEXT DEFAULT 'open', next_ping INT, reminded INT DEFAULT 0);
CREATE TABLE IF NOT EXISTS members(capt_id INT, user_id INT, name TEXT, pos TEXT, PRIMARY KEY(capt_id, user_id));
""")
try:                               # миграция со старой версии базы
    db.execute("ALTER TABLE members ADD COLUMN pos TEXT")
except sqlite3.OperationalError:
    pass
db.execute("UPDATE members SET pos='drg' WHERE pos IS NULL")
db.commit()


def quotas(n):
    return SPLIT.get(n) or (n >> 1, n - (n >> 1))


def members(cid):
    return db.execute("SELECT user_id, name, pos FROM members WHERE capt_id=? ORDER BY rowid", (cid,)).fetchall()


def groups(ms):
    return {p: [m for m in ms if m["pos"] == p] for p in POS}


def has_free(c, g):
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
        squad=SQUAD, count=c["cnt"], drg=names("drg"), les=names("les"), reserve=names("res"), credit=CREDIT))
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
    cap = {"drg": a, "les": b, "res": c["reserve"]}[pos]
    mine = next((m for lst in g.values() for m in lst if m["user_id"] == i.user.id), None)
    if mine and mine["pos"] == pos:
        return await i.response.send_message(f"Ты уже в списке: {POS[pos]}.", ephemeral=True)
    if len(g[pos]) >= cap:
        return await i.response.send_message(f"В {POS[pos]} мест нет.", ephemeral=True)
    with db:
        if mine:                                          # смена позиции = встаёшь в конец новой
            db.execute("DELETE FROM members WHERE capt_id=? AND user_id=?", (c["id"], i.user.id))
        db.execute("INSERT INTO members VALUES(?,?,?,?)", (c["id"], i.user.id, i.user.display_name, pos))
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
    embed, file, view = await build(capt_by_id(cur.lastrowid))
    msg = await i.channel.send("@everyone", embed=embed, file=file, view=view, allowed_mentions=PING)
    with db:
        db.execute("UPDATE capts SET message_id=? WHERE id=?", (msg.id, cur.lastrowid))
    await i.followup.send(f"Капт создан на {t:%H:%M} МСК.", ephemeral=True)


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
    ch = bot.get_channel(c["channel_id"]) or await bot.fetch_channel(c["channel_id"])
    ms, start = members(c["id"]), c["start_ts"]

    for k in range(c["reminded"], len(REMIND_AT)):        # «Заход» каждую минуту
        m = REMIND_AT[k]
        at = start - m * 60
        if now < at:
            break
        with db:
            db.execute("UPDATE capts SET reminded=? WHERE id=?", (k + 1, c["id"]))
        if now - at <= 90 and ms:                         # устаревшие напоминания не шлём
            head = f"🔔 **ЗАХОД** через {m} мин" if m else "🔥 **ЗАХОД!** Капт начался"
            await ch.send(f"{head} · сервер {c['server']} · {c['time']} МСК\n{mention_lines(ms)}" + SUB,
                          allowed_mentions=PING)

    if now >= start:                                      # капт начался: убираем кнопки
        with db:
            db.execute("UPDATE capts SET status='done' WHERE id=?", (c["id"],))
        try:
            await ch.get_partial_message(c["message_id"]).edit(view=None)
        except discord.HTTPException:
            pass
        return

    if c["status"] == "open" and now >= c["next_ping"]:   # набор: @everyone + постер каждые 3 мин
        with db:
            db.execute("UPDATE capts SET next_ping=? WHERE id=?", (now + RECRUIT_EVERY, c["id"]))
        if start - now > 180 and has_free(c, groups(ms)):
            await repost(c, ch)


@tasks.loop(seconds=10)
async def tick():
    now = int(time.time())
    for c in db.execute("SELECT * FROM capts WHERE status IN ('open','closed')").fetchall():
        try:
            await process(c, now)
        except Exception as e:
            print(f"[capt {c['id']}] {e!r}")


@tick.before_loop
async def _wait():
    await bot.wait_until_ready()


if __name__ == "__main__":
    bot.run(TOKEN)
