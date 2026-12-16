import asyncio
import json
import logging
import os
import re
import sqlite3
from pathlib import Path
from urllib.parse import quote

import discord
from discord import app_commands

log = logging.getLogger("alune")
mentions = discord.AllowedMentions.none()
LINE_CODES = {"TOP": "TOP", "JG": "JG", "JGL": "JG", "JUG": "JG", "JUNGLE": "JG", "MID": "MID",
              "AD": "AD", "ADC": "AD", "SUP": "SUP", "ALL": "ALL"}


ASSISTANT_ADMIN_ROLE = "보조관리자"

INVITE_ROUTES = ("없음", "홍보사이트", "듀오지지", "서버 멤버 초대")


class UserError(Exception):
    pass


def normalize(account, peak, positions):
    account = account.strip()
    peak = peak.strip().upper()
    lines = [LINE_CODES.get(line) for line in positions.upper().split()]
    if not re.fullmatch(r"[^#/\r\n]+#[\w]{2,5}", account):
        raise UserError("본인 명의 라이엇 ID를 닉#태그 형식으로 입력해 주세요.")
    if not re.fullmatch(r"(?:[IBSGPED][1-4]|(?:GM|M|C)\d{1,4})", peak):
        raise UserError("탑레는 P1, E2, M215, GM800, C1200처럼 입력해 주세요.")
    if not lines or not all(lines) or len(lines) > 5 or len(set(lines)) != len(lines):
        raise UserError("라인은 쉼표 없이 띄어쓰기로 구분하고 중복 없이 입력해 주세요. 예) TOP MID")
    if "ALL" in lines and len(lines) != 1:
        raise UserError("ALL은 단독으로 입력해 주세요.")
    positions = " ".join(lines)
    nickname = f"{account}/{peak}/{positions}"
    if len(nickname.encode("utf-16-le")) // 2 > 32:
        raise UserError("완성된 닉네임은 최대 32자입니다. 라인 약어와 입력 내용을 확인해 주세요.")
    return account, peak, positions, nickname


class Database:
    def __init__(self, path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            PRAGMA journal_mode = WAL;
            CREATE TABLE IF NOT EXISTS applications (
                id INTEGER PRIMARY KEY, member INTEGER NOT NULL, account TEXT NOT NULL,
                peak TEXT NOT NULL, positions TEXT NOT NULL, nickname TEXT NOT NULL,
                stage TEXT NOT NULL DEFAULT 'pending', reviewer INTEGER, marker INTEGER,
                review_message INTEGER, invite_route TEXT
            );
            CREATE TABLE IF NOT EXISTS presence (
                member INTEGER PRIMARY KEY, joins INTEGER NOT NULL DEFAULT 0,
                leaves INTEGER NOT NULL DEFAULT 0, kicks INTEGER NOT NULL DEFAULT 0,
                suppress_remove INTEGER NOT NULL DEFAULT 0, joined_at TEXT
            );
            CREATE TABLE IF NOT EXISTS panels (name TEXT PRIMARY KEY, message INTEGER NOT NULL);
        """)

        columns = self.db.execute("PRAGMA table_info(applications)").fetchall()
        if not any(column["name"] == "invite_route" for column in columns):
            self.db.execute("ALTER TABLE applications ADD COLUMN invite_route TEXT")

    def run(self, sql, *args):
        return self.db.execute(sql, args)

    def latest(self, member):
        return self.run(
            "SELECT * FROM applications WHERE member=? ORDER BY id DESC LIMIT 1", member
        ).fetchone()

    def panel(self, name):
        row = self.run("SELECT message FROM panels WHERE name=?", name).fetchone()
        return row["message"] if row else None

    def record_panel(self, name, message):
        self.run("INSERT OR REPLACE INTO panels VALUES (?, ?)", name, message)


class Registration(discord.ui.View):
    def __init__(self, bot):
        super().__init__(timeout=None)
        self.bot = bot

    @discord.ui.button(label="📝 닉네임 신청", style=discord.ButtonStyle.primary,
                       custom_id="alune:apply")
    async def apply(self, interaction, button):
        if not self.bot.valid_panel(interaction, "registration", self.bot.registration_id):
            return await interaction.response.send_message("최신 등록 안내를 이용해 주세요.", ephemeral=True)
        await interaction.response.send_modal(Application(self.bot))

    @discord.ui.button(label="내 신청 상태", style=discord.ButtonStyle.secondary,
                       custom_id="alune:status")
    async def status(self, interaction, button):
        await self.bot.show_status(interaction)


class Application(discord.ui.Modal, title="내전 참가 신청 (탑레 기준)"):
    account = discord.ui.Label(
        text="본인 명의 계정 닉#태그",
        component=discord.ui.TextInput(placeholder="소환사명#KR1", max_length=30),
    )
    peak = discord.ui.Label(
        text="최근 3년간 최고 티어 (마감 기준 X)",
        component=discord.ui.TextInput(placeholder="P1, E2, M215, GM800, C1200", max_length=8),
    )
    positions = discord.ui.Label(
        text="주라인 부라인 (띄어쓰기 또는 ALL)",
        component=discord.ui.TextInput(placeholder="TOP MID 또는 ALL", max_length=30),
    )
    route = discord.ui.Label(
        text="초대 경로",
        component=discord.ui.Select(
            placeholder="초대 경로를 선택해 주세요",
            options=[discord.SelectOption(label=route) for route in INVITE_ROUTES],
        ),
    )
    inviter = discord.ui.Label(
        text="초대한 사람",
        description="‘서버 멤버 초대’를 고른 경우에만 선택해 주세요.",
        component=discord.ui.UserSelect(placeholder="초대한 멤버 검색", min_values=0, required=False),
    )

    def __init__(self, bot):
        super().__init__(timeout=300)
        self.bot = bot

    async def on_submit(self, interaction):
        routes = self.route.component.values
        inviters = self.inviter.component.values
        await self.bot.reply(
            interaction, self.bot.submit, self.account.component.value,
            self.peak.component.value, self.positions.component.value,
            routes[0] if routes else None, inviters[0].id if inviters else None,
        )


class Review(discord.ui.View):
    def __init__(self, bot, disabled=False):
        super().__init__(timeout=None)
        self.bot = bot
        for item in self.children:
            item.disabled = disabled

    @discord.ui.button(label="✅ 수락", style=discord.ButtonStyle.success, custom_id="alune:accept")
    async def accept(self, interaction, button):
        await self.bot.reply(interaction, self.bot.review, True)

    @discord.ui.button(label="✖ 거절", style=discord.ButtonStyle.danger, custom_id="alune:reject")
    async def reject(self, interaction, button):
        await self.bot.reply(interaction, self.bot.review, False)


class Alune(discord.Client):
    def __init__(self):
        intents = discord.Intents.default()
        intents.message_content = True
        intents.guild_messages = True
        intents.moderation = True
        self._leaving = set()
        self._audit_lock = asyncio.Lock()
        self._audit_pages = {}
        self._used_counts = {}
        self._recent_deletes = []
        intents.members = True
        super().__init__(intents=intents, allowed_mentions=mentions)
        self.guild_id = int(os.environ["GUILD_ID"])
        self.registration_id = int(os.environ["REGISTRATION_CHANNEL_ID"])
        self.rules_id = int(os.getenv("RULES_CHANNEL_ID") or 0)
        self.log_id = int(os.environ["MEMBER_LOG_CHANNEL_ID"])
        self.unverified_id = int(os.environ["UNVERIFIED_ROLE_ID"])
        self.confirmed_id = int(os.getenv("RULES_CONFIRMED_ROLE_ID") or 0)
        self.scrim_id = int(os.environ["SCRIM_ROLE_ID"])
        self.referrer_roles = {
            int(member): int(role)
            for member, role in json.loads(os.getenv("APPROVER_ROLE_MAP") or "{}").items()
        }
        if self.unverified_id == self.scrim_id:
            raise ValueError("미인증, 내전 역할 ID는 서로 달라야 합니다.")
        self.data = Database(os.getenv("DB_PATH", "data/alune.sqlite3"))
        self.lock = asyncio.Lock()
        self.tree = app_commands.CommandTree(self)
        self.guild_ref = discord.Object(id=self.guild_id)
        self.tree.add_command(registration_command, guild=self.guild_ref)

    async def on_guild_join(self, guild):
        await self._leave_other(guild)

    async def on_guild_available(self, guild):
        await self._leave_other(guild)

    async def _leave_other(self, guild):
        if guild.id == self.guild_id or guild.id in self._leaving:
            return
        self._leaving.add(guild.id)
        try:
            await guild.leave()
            log.info("외부 서버 자동 퇴장 %s", guild.id)
        except discord.NotFound:
            pass
        except discord.HTTPException:
            log.exception("외부 서버 퇴장 실패 %s", guild.id)
        finally:
            self._leaving.discard(guild.id)

    def _destination(self, gid, cid):
        if gid != self.guild_id:
            return
        guild = self.get_guild(gid)
        if not guild:
            return
        configured = os.getenv("MESSAGE_LOG_CHANNEL_ID", "").strip()
        if configured:
            match = re.fullmatch(r"(?:<#([0-9]+)>|#?([0-9]+))", configured)
            if not match:
                log.error("[메시지로그] MESSAGE_LOG_CHANNEL_ID 형식 오류. 숫자 ID를 입력하세요.")
                return
            channel_id = int(match[1] or match[2])
            dest = guild.get_channel(channel_id)
            if not isinstance(dest, discord.TextChannel):
                log.error("[메시지로그] 서버 %s에서 텍스트 채널 %s 찾기 실패. ID와 접근 권한 확인", gid, channel_id)
                return
        else:
            matches = [c for c in guild.text_channels if re.sub(r"[^가-힣a-zA-Z0-9]", "", c.name) == "로그"]
            if len(matches) != 1:
                log.error("[메시지로그] 로그 채널 후보 %s개. MESSAGE_LOG_CHANNEL_ID 지정 필요", len(matches))
                return
            dest = matches[0]
        return dest

    def _check_message_log(self, guild):
        dest = self._destination(guild.id, None)
        if dest is None:
            return
        try:
            self.channel(guild, dest.id, private=True)
        except UserError as exc:
            log.error("[메시지로그] %s", exc)
            return
        hidden = [c.id for c in guild.text_channels if not c.permissions_for(guild.me).view_channel]
        log.info("[메시지로그] 준비 완료 | 서버=%s 대상=%s 메시지=%s 본문=%s",
                 guild.id, dest.id, self.intents.guild_messages, self.intents.message_content)
        if hidden:
            log.warning("[메시지로그] 채널 보기 권한 없음 (최대 30개 표시): %s", hidden[:30])

    async def _deletion_actor(self, event, uid=None, bulk=False):
        guild = self.get_guild(event.guild_id)
        if not guild or not getattr(guild, "me", None) or not guild.me.guild_permissions.view_audit_log:
            return "확인 불가 · 알룬에 감사 로그 보기 권한이 필요해요."
        if not bulk and not uid:
            return "확인 불가 · 원본 작성자 정보 없음"
        now = discord.utils.utcnow()
        key = (bulk, event.channel_id, uid)
        size = len(event.message_ids) if bulk else 1
        # 같은 채널·작성자에 대한 근접한 삭제가 여러 건이면 개별 매칭하지 않는다.
        self._recent_deletes = [(k,t) for k,t in self._recent_deletes if (now-t).total_seconds() < 15]
        self._recent_deletes.append((key, now))
        action = discord.AuditLogAction.message_bulk_delete if bulk else discord.AuditLogAction.message_delete
        try:
            for delay in (1.5, 2.0):
                await asyncio.sleep(delay)
                async with self._audit_lock:
                    checked = discord.utils.utcnow()
                    last, rows = self._audit_pages.get(bulk, (None, []))
                    if last is None or (checked-last).total_seconds() > 0.8:
                        entries = [e async for e in guild.audit_logs(limit=50, action=action)]
                        previous = {e.id: (count, stamp) for e,count,stamp in rows}
                        rows = []
                        for e in entries:
                            count = int(e.extra.count)
                            old, stamp = previous.get(e.id, (0, e.created_at))
                            if old and count > old:
                                # 합쳐진 감사 기록은 직전 조회가 최근일 때만 증가분을 사용한다.
                                stamp = checked if (checked-last).total_seconds() <= 6 else e.created_at
                            rows.append((e, count, stamp))
                        self._audit_pages[bulk] = (checked, rows)
                    candidates = []
                    for e,count,stamp in rows:
                        target = getattr(e.target, "id", None)
                        channel = target if bulk else getattr(e.extra.channel, "id", None)
                        if channel != event.channel_id or (not bulk and target != uid):
                            continue
                        if not -3 <= (stamp-now).total_seconds() <= 6:
                            continue
                        if self._used_counts.get(e.id, 0) >= count:
                            continue
                        candidates.append((e,count))
                    if not candidates:
                        continue
                    ambiguous = len(candidates) != 1 or any(
                        k == key and t is not now and abs((t-now).total_seconds()) <= 4
                        for k,t in self._recent_deletes)
                    for e,count in candidates:
                        if count - self._used_counts.get(e.id, 0) != size:
                            ambiguous = True
                        self._used_counts[e.id] = count
                    while len(self._used_counts) > 512:
                        self._used_counts.pop(next(iter(self._used_counts)))
                    if ambiguous:
                        return "확인 불가 · 여러 삭제 기록이 겹쳐요."
                    actor = candidates[0][0].user_id
                    if actor:
                        return f"<@{actor}> (`{actor}`) · 감사 로그 기준 추정"
                    return "확인 불가 · 감사 기록에 처리자 없음"
        except discord.Forbidden:
            return "확인 불가 · 감사 로그 보기 권한 부족"
        except discord.HTTPException:
            log.exception("[메시지로그] 감사 로그 조회 실패")
            return "확인 불가 · 감사 로그 조회 실패"
        return "확인 불가 · 일치하는 감사 기록 없음 (직접 삭제 포함)"

    async def _record(self, dest, title, cid, mid, uid, fields, *, author=None, deleted_by=None, deleted_at=None):
        who = "작성자 미상"
        if uid:
            account = author or self.get_user(int(uid))
            tag = discord.utils.escape_markdown(str(account)) if account else ""
            who = f"<@{uid}> (" + (f"**{tag}**, " if tag else "") + f"`{uid}`)"
        descriptions = {
            "메시지 삭제": f"누군가가 {who}의 메시지를 삭제했습니다.",
            "메시지 수정": f"{who} 님이 메시지를 수정했습니다.",
            "메시지 고정": f"누군가가 {who}의 메시지를 고정했습니다.",
            "메시지 고정 해제": f"누군가가 {who}의 메시지 고정을 해제했습니다.",
            "메시지 업데이트 · 수정 여부 미확인": f"{who}의 메시지가 업데이트되었습니다. (수정 여부 미확인)",
        }
        description = descriptions.get(title, title)
        if title not in descriptions and uid:
            description += f"\n작성자 {who}"
        colour = 0xff0000 if "삭제" in title else 0xffb020 if "수정" in title else 0x5865f2
        embed = discord.Embed(description=description, timestamp=deleted_at or discord.utils.utcnow(), colour=colour)
        embed.add_field(name="채널", value=f"> <#{cid}> (`{cid}`)", inline=False)
        if mid:
            fields = [*fields, ("메시지 아이디", str(mid))]
        if deleted_by:
            fields = [*fields, ("삭제자", deleted_by)]
        for key, value in fields:
            value = str(value or "(텍스트 없음)")
            embed.add_field(name=key, value=value[:1023] + "…" if len(value)>1024 else value,
                            inline=False)
        try:
            await dest.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            log.exception("[메시지로그] 전송 실패 | 대상=%s 원본=%s 종류=%s", dest.id, cid, title)
        else:
            log.info("[메시지로그] 전송 완료 | 대상=%s 원본=%s 종류=%s", dest.id, cid, title)

    async def on_raw_message_delete(self, event):
        dest = self._destination(event.guild_id, event.channel_id)
        if not dest:
            return
        msg = event.cached_message
        if dest.id == event.channel_id and (not msg or (self.user and msg.author.id == self.user.id)):
            return  # 로그 자체를 삭제했을 때 재게시 방지
        body = msg.content if msg else "캐시에 없어 확인할 수 없어요."
        if msg and msg.attachments:
            body += "\n" + ", ".join(a.filename for a in msg.attachments)
        at = discord.utils.utcnow()
        actor = await self._deletion_actor(event, msg.author.id if msg else None)
        await self._record(dest, "메시지 삭제", event.channel_id, event.message_id,
                           msg.author.id if msg else None,
                           [("메시지 내용", body)], author=msg.author if msg else None,
                           deleted_by=actor, deleted_at=at)

    async def on_raw_bulk_message_delete(self, event):
        dest = self._destination(event.guild_id, event.channel_id)
        if not dest:
            return
        rows = [f"{m.id} · {m.author} ({m.author.id}) · {m.content[:250]}"
                for m in event.cached_messages]
        fields = [("저장된 메시지 일부", "\n".join(rows) or "캐시 없음"),
                  ("메시지 ID 목록", ", ".join(map(str, sorted(event.message_ids))))]
        at = discord.utils.utcnow()
        actor = await self._deletion_actor(event, bulk=True)
        await self._record(dest, f"메시지 일괄 삭제 · {len(event.message_ids)}개",
                           event.channel_id, None, None, fields, deleted_by=actor, deleted_at=at)

    async def on_raw_message_edit(self, event):
        dest = self._destination(event.guild_id, event.channel_id)
        if not dest:
            return
        old, data = event.cached_message, event.data
        info = data.get("author") or {}
        uid = old.author.id if old else info.get("id")
        author = old.author if old else self.get_user(int(uid)) if uid else None
        args = (event.channel_id, event.message_id, uid)
        if old and "pinned" in data and old.pinned != data["pinned"]:
            await self._record(dest, "메시지 고정" if data["pinned"] else "메시지 고정 해제",
                               *args, [("메시지 내용", old.content)], author=author)
        # 고정 상태 변경은 유지하고 본문 수정만 필터링한다.
        if (getattr(author, "bot", False) or info.get("bot") or data.get("webhook_id")
                or getattr(old, "webhook_id", None) or (self.user and str(uid) == str(self.user.id))):
            return
        if not old and not author and not info.get("username") and "bot" not in info:
            return  # 작성자 정보가 없는 부분 업데이트
        if "content" in data:
            if old and old.content != data["content"]:
                await self._record(dest, "메시지 수정", *args,
                                   [("수정 전", old.content), ("수정 후", data["content"])], author=author)
            elif not old and data.get("edited_timestamp"):
                await self._record(dest, "메시지 업데이트 · 수정 여부 미확인", *args,
                                   [("현재 내용", data["content"])], author=author)

    async def on_audit_log_entry_create(self, entry):
        if entry.guild.id != self.guild_id:
            return
        action = entry.action.name
        names = {"message_delete": "메시지 삭제", "message_bulk_delete": "메시지 일괄 삭제",
                 "message_pin": "메시지 고정", "message_unpin": "메시지 고정 해제"}
        if action not in names:
            return
        bulk = action == "message_bulk_delete"
        cid = getattr(entry.target, "id", None) if bulk else getattr(getattr(entry.extra, "channel", None), "id", None)
        if not cid:
            return
        dest = self._destination(entry.guild.id, cid)
        if not dest:
            return
        mid = getattr(entry.extra, "message_id", None)
        actor = entry.user_id
        fields = [("처리자", f"<@{actor}> · {actor}" if actor else "확인 불가")]
        if "delete" in action:
            fields.append(("감사 기록", f"{entry.extra.count}개 · 개별 메시지 ID 미제공"))
        if cid == dest.id and self.user and getattr(entry.target, "id", None) == self.user.id:
            return
        await self._record(dest, "감사 로그 · " + names[action], cid, mid,
                           None if bulk else getattr(entry.target, "id", None), fields)

    async def setup_hook(self):
        self.add_view(Registration(self))
        self.add_view(Review(self))
        await self.tree.sync(guild=self.guild_ref)

    async def on_ready(self):
        for other in list(self.guilds):
            await self._leave_other(other)
        log.info("Connected as %s", self.user)
        guild = self.get_guild(self.guild_id)
        if guild is None:
            log.warning("입퇴장 기록 서버 ID를 확인해 주세요: %s", self.guild_id)
            return
        self._check_message_log(guild)
        await self.remove_rules_panel(guild)
        try:
            previous = self.data.panel("registration")
            if previous:
                channel = self.channel(guild, self.registration_id)
                message = await channel.fetch_message(previous)
                if message.author.id == self.user.id and message.embeds:
                    embed = message.embeds[0]
                    for i, field in enumerate(embed.fields):
                        if field.name == "⚠️ 주의사항" and "규칙 확인을 완료하면" in field.value:
                            value = field.value.replace(
                                f"• 관리자 승인 후 <#{self.rules_id}>에서 규칙 확인을 완료하면 내전 역할이 지급돼요.",
                                "• 관리자 승인 후 미인증 역할이 회수되고 내전 역할이 자동 지급돼요.")
                            embed.set_field_at(i, name=field.name, value=value, inline=field.inline)
                            await message.edit(embed=embed, view=Registration(self))
        except (discord.HTTPException, UserError):
            log.exception("Registration notice update failed")
        try:
            self.channel(guild, self.log_id, private=True)
        except UserError as exc:
            log.warning("입퇴장 기록 설정: %s", exc)
        else:
            log.info("입퇴장 기록 채널 확인 완료: %s", self.log_id)

    async def reply(self, interaction, operation, *args):
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            if interaction.guild_id != self.guild_id:
                raise UserError("여 운 서버에서만 사용할 수 있어요.")
            result = await operation(interaction, *args)
        except UserError as exc:
            result = str(exc)
        except (discord.HTTPException, sqlite3.Error):
            log.exception("Interaction failed: %s", operation.__name__)
            result = "처리 중 오류가 발생했어요. 채널·역할 권한을 확인한 뒤 다시 시도해 주세요."
        await interaction.followup.send(result, ephemeral=True)

    def valid_panel(self, interaction, name, channel_id):
        return (
            interaction.guild_id == self.guild_id
            and interaction.channel_id == channel_id
            and interaction.message is not None
            and interaction.message.id == self.data.panel(name)
        )

    def channel(self, guild, channel_id, private=False):
        channel = guild.get_channel(channel_id)
        if not isinstance(channel, discord.TextChannel):
            raise UserError(f"텍스트 채널 설정을 확인해 주세요. 채널 ID {channel_id}")
        if private:
            if guild.me is None:
                raise UserError("서버에서 알룬 봇 멤버를 찾지 못했어요.")
            permissions = channel.permissions_for(guild.me)
            required = {
                "채널 보기": permissions.view_channel,
                "메시지 보내기": permissions.send_messages,
                "링크 임베드": permissions.embed_links,
            }
            missing = ", ".join(name for name, granted in required.items() if not granted)
            if missing:
                raise UserError(f"<#{channel_id}> 채널에서 알룬에게 필요한 권한: {missing}")
        return channel

    def role(self, guild, role_id, marker=False):
        role = guild.get_role(role_id)
        if role is None or not role.is_assignable():
            raise UserError(f"알룬이 관리할 수 있는 역할 ID인지 확인해 주세요. 역할 ID {role_id}")
        if marker and (role.permissions.value or role_id in {self.scrim_id, self.confirmed_id, self.unverified_id}
                       or any(channel.overwrites_for(role).pair()[0].value for channel in guild.channels)):
            raise UserError("담당 관리자 이름 역할은 권한이 없는 표시용 역할이어야 해요.")
        return role

    async def remove_rules_panel(self, guild):
        # Remove only the old bot-managed confirmation panel, not server rules.
        previous = self.data.panel("rules")
        if not previous or not self.rules_id:
            return
        try:
            channel = self.channel(guild, self.rules_id)
            message = await channel.fetch_message(previous)
            if message.author.id == self.user.id:
                await message.edit(embed=discord.Embed(title="🌙 서버·내전 규칙 안내", description="서버·내전 규칙을 읽어 주세요. 별도의 확인 버튼은 필요하지 않아요.", color=0x8D7CE4), view=None)
                self.data.run("DELETE FROM panels WHERE name=?", "rules")
        except discord.NotFound:
            self.data.run("DELETE FROM panels WHERE name=?", "rules")
        except (discord.HTTPException, UserError):
            log.exception("Old rules button cleanup failed")

    async def show_status(self, interaction):
        if not self.valid_panel(interaction, "registration", self.registration_id):
            return await interaction.response.send_message("최신 등록 안내를 이용해 주세요.", ephemeral=True)
        row = self.data.latest(interaction.user.id)
        replies = {
            "pending": "관리자가 신청을 검토 중이에요.",
            "approving": "관리자가 신청을 처리 중이에요.",
            "approved": "신청이 승인됐어요. 아직 내전 역할이 없다면 관리자에게 문의해 주세요.",
            "confirmed": "인증이 완료됐어요. 내전에 참가할 수 있어요.",
            "rejected": "신청이 거절됐어요. 내용을 확인한 후 다시 신청할 수 있어요.",
        }
        await interaction.response.send_message(
            replies.get(row["stage"] if row else None, "닉네임 신청 버튼으로 먼저 신청해 주세요."),
            ephemeral=True,
        )

    async def post_panel(self, guild, name):
        if name == "registration":
            channel = self.channel(guild, self.registration_id)
            embed = discord.Embed(title="🎮 내전 참가 신청 및 닉네임 등록", color=0x8D7CE4)
            embed.add_field(name="📌 작성 양식",
                            value="`본인 명의 계정 닉#태그 / 최근 3년 탑레 / 주·부라인 / 초대 경로`\n라인 예시: `TOP MID` 또는 `ALL`", inline=False)
            embed.add_field(name="⚠️ 주의사항", value=(
                "• 시즌 마감 티어가 아닌 최근 3년간 달성한 최고 티어를 적어 주세요.\n"
                "• 위장 티어 적발 시 즉시 추방 처리됩니다. (FOW S14-1 이후 탑레 대조)\n"
                "• 관리자 승인 후 미인증 역할이 회수되고 내전 역할이 자동 지급돼요."),
                inline=False)
            embed.set_footer(text="신청 후 ‘내 신청 상태’에서 승인 여부와 다음 단계를 확인할 수 있어요.")
            view = Registration(self)
        previous = self.data.panel(name)
        message = await channel.send(embed=embed, view=view)
        self.data.record_panel(name, message.id)
        if previous:
            try:
                await channel.get_partial_message(previous).delete()
            except discord.NotFound:
                pass
            except discord.HTTPException:
                log.exception("Old %s panel could not be deleted; its buttons are inactive", name)

    def review_embed(self, row):
        state = row["stage"]
        titles = {"approved": "✅ 승인 완료", "rejected": "❌ 거절 완료"}
        embed = discord.Embed(title="📥 내전 참가 승인 요청 (탑레 확인 필요)",
                              description="⚠️ 위장 티어 여부 검증 (FOW S14-1~현재 기준)\n"
                              f"[🔗 FOW 전적 바로가기](https://www.fow.lol/find/kr/{quote(row['account'].replace('#', '-'), safe='')})",
                              color={"approved": 0x2ECC71, "rejected": 0xE74C3C}.get(state, 0x8D7CE4))
        embed.add_field(name="디스코드 유저", value=f"<@{row['member']}> (`{row['member']}`)", inline=False)
        clean = discord.utils.escape_markdown
        embed.add_field(name="적용될 닉네임", value=clean(row["nickname"]), inline=False)
        embed.add_field(name="제출 내용", value=(
            f"• 계정 {clean(row['account'])}\n• 3개년 탑레 {row['peak']}\n• 주/부라인 {row['positions']}\n"
            f"• 초대 경로 {row['invite_route'] or '미기록'}"),
            inline=False)
        if state in titles:
            embed.add_field(name="승인 결과", value=f"{titles[state]} · 처리자 <@{row['reviewer']}>", inline=False)
        return embed

    async def submit(self, interaction, account, peak, positions, route, inviter_id):
        if interaction.channel_id != self.registration_id:
            raise UserError("자기소개 채널의 닉네임 등록 안내에서 신청해 주세요.")
        values = normalize(account, peak, positions)
        if route not in INVITE_ROUTES:
            raise UserError("초대 경로를 선택해 주세요.")
        if route == "서버 멤버 초대" and inviter_id is None:
            raise UserError("서버 멤버 초대를 선택했다면 초대한 사람도 선택해 주세요.")
        if route != "서버 멤버 초대" and inviter_id is not None:
            raise UserError("초대한 사람은 ‘서버 멤버 초대’를 선택한 경우에만 입력해 주세요.")
        invite_route = f"<@{inviter_id}>" if inviter_id is not None else route
        async with self.lock:
            member = interaction.user
            row = self.data.latest(member.id)
            if row and row["stage"] in {"pending", "approving", "approved", "confirmed"}:
                raise UserError("이미 신청했어요. 등록 안내의 ‘내 신청 상태’에서 확인해 주세요.")
            if self.unverified_id not in {role.id for role in member.roles}:
                raise UserError("미인증 역할이 없어요. 관리자에게 문의해 주세요.")
            channel = self.channel(interaction.guild, self.registration_id)
            request = self.data.run(
                "INSERT INTO applications (member, account, peak, positions, nickname, invite_route) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                member.id, *values, invite_route).lastrowid
            try:
                message = await channel.send(embed=self.review_embed(self.data.latest(member.id)), view=Review(self))
            except discord.HTTPException:
                self.data.run("DELETE FROM applications WHERE id=?", request)
                raise
            self.data.run("UPDATE applications SET review_message=? WHERE id=?", message.id, request)
        return "신청을 접수했어요. 등록 안내의 ‘내 신청 상태’를 누르면 본인만 승인 결과와 다음 단계 안내를 볼 수 있어요."

    async def referrer_marker(self, guild, row):
        # Existing requests store the selected inviter as a Discord mention.
        mention = re.fullmatch(r"<@!?(\d+)>", row["invite_route"] or "")
        if mention is None:
            return None
        inviter_id = int(mention.group(1))
        if inviter_id == row["member"]:
            return None
        try:
            inviter = await guild.fetch_member(inviter_id)
        except discord.NotFound:
            return None
        if inviter.bot or not inviter.guild_permissions.administrator:
            return None
        marker_id = self.referrer_roles.get(inviter_id)
        if marker_id is None:
            raise UserError("추천 관리자의 표시 역할이 APPROVER_ROLE_MAP에 등록되어 있지 않아 역할 지급을 건너뛰었어요.")
        return self.role(guild, marker_id, marker=True)

    async def review(self, interaction, accept):
        reviewer = interaction.user
        can_review = reviewer.guild_permissions.administrator or any(
            role.name == ASSISTANT_ADMIN_ROLE for role in reviewer.roles
        )
        if not can_review or interaction.message is None:
            raise UserError("관리자 또는 보조관리자만 신청을 수락하거나 거절할 수 있어요.")
        guild = interaction.guild
        async with self.lock:
            row = self.data.run("SELECT * FROM applications WHERE review_message=?",
                                interaction.message.id).fetchone()
            if not row or row["stage"] == "closed":
                raise UserError("이미 만료된 신청이에요.")
            if row["stage"] in {"approved", "confirmed", "rejected"}:
                await interaction.message.edit(view=Review(self, disabled=True))
                return "이미 처리된 신청이에요."
            if row["stage"] == "approving" and (not accept or row["reviewer"] != interaction.user.id):
                raise UserError("승인을 시작한 관리자가 수락 버튼을 다시 눌러 마저 처리해야 해요.")
            failures = []
            if accept:
                marker = None
                try:
                    marker = await self.referrer_marker(guild, row)
                except UserError as exc:
                    failures.append(str(exc))
                try:
                    member = await guild.fetch_member(row["member"])
                except discord.NotFound:
                    raise UserError("신청자가 서버에 없어요.") from None
                self.data.run("UPDATE applications SET stage='approving', reviewer=?, marker=? WHERE id=?",
                              reviewer.id, marker.id if marker else None, row["id"])
                await member.edit(nick=row["nickname"], reason="알룬 내전 참가 신청 승인")
                if marker is not None:
                    await member.add_roles(marker, reason="알룬 관리자 추천인 표시")
                scrim = self.role(guild, self.scrim_id)
                unverified = self.role(guild, self.unverified_id)
                await member.add_roles(scrim, reason="알룬 내전 참가 자격 부여")
                await member.remove_roles(unverified, reason="알룬 인증 완료")
            state = "approved" if accept else "rejected"
            self.data.run("UPDATE applications SET stage=?, reviewer=? WHERE id=?",
                          state, interaction.user.id, row["id"])
            current = self.data.latest(row["member"])
            try:
                await interaction.message.edit(embed=self.review_embed(current), view=Review(self, disabled=True))
            except discord.HTTPException:
                log.exception("Could not refresh review message")
                failures.append("검토 임베드 갱신 실패")
            if not accept:
                return "신청을 거절했어요." + (f" ({', '.join(failures)})" if failures else "")
            try:
                await self.post_panel(guild, "registration")
            except (discord.HTTPException, UserError):
                log.exception("Registration panel repost failed")
                failures.append("등록 임베드 재게시 실패. /닉네임등록 으로 다시 띄울 수 있어요.")
            return "신청을 승인했어요. 미인증 역할 회수 및 내전 역할 지급을 완료했어요." + (" " + " ".join(failures) if failures else "")

    async def log_event(self, guild, user, title, color, detail=None):
        try:
            channel = self.channel(guild, self.log_id, private=True)
            row = self.data.run("SELECT * FROM presence WHERE member=?", user.id).fetchone()
            embed = discord.Embed(title=title, color=color, timestamp=discord.utils.utcnow())
            embed.description = f"<@{user.id}> · `{user.id}`"
            embed.add_field(name="누적 입퇴장", value=(
                f"입장 **{row['joins']}회** · 퇴장 **{row['leaves']}회** · "
                f"알룬 자동 추방 **{row['kicks']}회**"), inline=False)
            if detail:
                embed.add_field(name="처리 내용", value=detail, inline=False)
            await channel.send(embed=embed)
        except UserError as exc:
            log.warning("입퇴장 기록 '%s' 게시 실패 (멤버 %s): %s", title, user.id, exc)
        except discord.HTTPException:
            log.exception("Could not post member event %s for %s", title, user.id)

    async def on_member_join(self, member):
        if member.guild.id != self.guild_id or member.bot:
            return
        async with self.lock:
            guild = member.guild
            stamp = member.joined_at.isoformat() if member.joined_at else None
            row = self.data.run("SELECT * FROM presence WHERE member=?", member.id).fetchone()
            if row and stamp and row["joined_at"] == stamp:
                return
            self.data.run("""
                INSERT INTO presence(member, joins, joined_at) VALUES (?, 1, ?)
                ON CONFLICT(member) DO UPDATE SET joins=joins+1,
                    joined_at=excluded.joined_at, suppress_remove=0
            """, member.id, stamp)
            await self.log_event(guild, member, "📥 서버 입장", 0x2ECC71)
            if row and row["leaves"] >= 3:
                self.data.run("UPDATE presence SET suppress_remove=suppress_remove+1 WHERE member=?", member.id)
                try:
                    await member.kick(reason="알룬 자동 추방 · 누적 퇴장 3회 이상")
                except discord.HTTPException:
                    self.data.run("UPDATE presence SET suppress_remove=suppress_remove-1 WHERE member=?", member.id)
                    await self.log_event(guild, member, "⚠️ 자동 추방 실패", 0xF39C12,
                                         "알룬의 멤버 추방 권한과 역할 순서를 확인해 주세요.")
                else:
                    self.data.run("UPDATE presence SET kicks=kicks+1 WHERE member=?", member.id)
                    await self.log_event(guild, member, "🚫 자동 추방", 0xE74C3C,
                                         "누적 퇴장 3회 이상인 유저가 재입장했어요.")
                    return
            try:
                await member.add_roles(self.role(guild, self.unverified_id), reason="알룬 신규 입장")
            except (UserError, discord.HTTPException):
                await self.log_event(guild, member, "⚠️ 미인증 역할 지급 실패", 0xF39C12,
                                     "미인증 역할 ID와 알룬의 역할 관리 권한을 확인해 주세요.")
                log.exception("Could not assign unverified role")

    async def on_raw_member_remove(self, payload):
        if payload.guild_id != self.guild_id or payload.user.bot:
            return
        async with self.lock:
            user = payload.user
            row = self.data.run("SELECT * FROM presence WHERE member=?", user.id).fetchone()
            self.data.run("UPDATE applications SET stage='closed' WHERE member=? AND stage != 'closed'", user.id)
            if row and row["suppress_remove"]:
                self.data.run("UPDATE presence SET suppress_remove=suppress_remove-1 WHERE member=?", user.id)
                return
            self.data.run("""
                INSERT INTO presence(member, leaves) VALUES (?, 1)
                ON CONFLICT(member) DO UPDATE SET leaves=leaves+1
            """, user.id)
            guild = self.get_guild(self.guild_id)
            if guild:
                await self.log_event(guild, user, "📤 서버 퇴장", 0xE67E22)


async def admin_panel(interaction, name):
    if not interaction.user.guild_permissions.administrator:
        raise UserError("관리자만 게시할 수 있어요.")
    bot = interaction.client
    async with bot.lock:
        await bot.post_panel(interaction.guild, name)
    return "안내 임베드를 게시했어요."


@app_commands.command(name="닉네임등록", description="자기소개 채널에 알룬 닉네임 등록 임베드를 게시해요.")
@app_commands.default_permissions(administrator=True)
async def registration_command(interaction: discord.Interaction):
    await interaction.client.reply(interaction, admin_panel, "registration")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    Alune().run(os.environ["DISCORD_TOKEN"])
