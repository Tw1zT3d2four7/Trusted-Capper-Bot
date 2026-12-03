import logging
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands

from . import config, db
from . import stats as st

log = logging.getLogger("trusted-capper")
MAX_CSV_BYTES = 2 * 1024 * 1024


def is_staff(member):
    if member.guild_permissions.manage_roles:
        return True
    return bool(config.STAFF_ROLE_ID and any(r.id == config.STAFF_ROLE_ID for r in member.roles))


async def dm(user, text):
    try:
        await user.send(text)
    except discord.HTTPException:
        pass


def stats_text(s):
    span = f"{s['first']} → {s['last']}" if s["first"] else "n/a"
    return (
        f"**Bets:** {s['bets']} ({s['wins']}W-{s['losses']}L-{s['pushes']}P, {s['pending']} pending)\n"
        f"**Win rate:** {s['win_rate']:.1f}%\n"
        f"**Profit:** {s['units']:+.2f}u on {s['risked']:.2f}u risked\n"
        f"**ROI:** {s['roi']:+.1f}%\n"
        f"**Span:** {s['days']} days ({span})"
    )


def review_embed(app_id, member, s, checks, source, link, notes, proof, skipped):
    e = discord.Embed(title=f"Trusted Capper Application #{app_id}", color=discord.Color.blurple())
    e.set_author(name=str(member), icon_url=member.display_avatar.url)
    e.add_field(name="Applicant", value=f"{member.mention} (`{member.id}`)", inline=False)
    e.add_field(name="Tracking source", value=source[:1000] or "n/a", inline=True)
    e.add_field(name="Link", value=link[:1000] if link else "n/a", inline=True)
    if s["bets"]:
        e.add_field(name="Submitted record", value=stats_text(s), inline=False)
        lines = "\n".join(f"{'✅' if ok else '❌'} {t}" for ok, t in checks)
        passed = sum(1 for ok, _ in checks if ok)
        e.add_field(name=f"Automatic checks ({passed}/{len(checks)})", value=lines, inline=False)
        if skipped:
            e.add_field(name="Skipped rows", value=f"{skipped} rows could not be parsed", inline=False)
    else:
        e.add_field(name="Submitted record", value="No CSV submitted — screenshot/proof only. Review manually.", inline=False)
    if notes:
        e.add_field(name="Notes", value=notes[:1000], inline=False)
    if proof:
        if (proof.content_type or "").startswith("image/"):
            e.set_image(url=proof.url)
        else:
            e.add_field(name="Proof", value=proof.url, inline=False)
    return e


async def finalize(message, color, text):
    e = message.embeds[0]
    e.color = color
    e.add_field(name="Decision", value=text, inline=False)
    await message.edit(embed=e, view=None)


class DenyModal(discord.ui.Modal, title="Deny application"):
    reason = discord.ui.TextInput(
        label="Reason (sent to the applicant)", style=discord.TextStyle.paragraph, max_length=500
    )

    def __init__(self, app, message):
        super().__init__()
        self.app = app
        self.message = message

    async def on_submit(self, inter: discord.Interaction):
        await inter.response.defer()
        await db.decide(self.app["id"], "denied", inter.user.id, str(self.reason))
        await finalize(self.message, discord.Color.red(), f"❌ Denied by {inter.user.mention}: {self.reason}")
        try:
            user = await inter.client.fetch_user(self.app["user_id"])
            await dm(user, f"Your Trusted Capper application was not approved.\n**Reason:** {self.reason}")
        except discord.HTTPException:
            pass


class ReviewView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    async def interaction_check(self, inter: discord.Interaction):
        if is_staff(inter.user):
            return True
        await inter.response.send_message("Only staff can review applications.", ephemeral=True)
        return False

    @discord.ui.button(label="Approve", style=discord.ButtonStyle.success, custom_id="tc:approve")
    async def approve(self, inter: discord.Interaction, button: discord.ui.Button):
        app = await db.app_by_message(inter.message.id)
        if not app or app["status"] != "pending":
            return await inter.response.send_message("This application was already handled.", ephemeral=True)
        await inter.response.defer()
        role = inter.guild.get_role(config.ROLE_ID)
        try:
            member = await inter.guild.fetch_member(app["user_id"])
        except discord.NotFound:
            await db.decide(app["id"], "denied", inter.user.id, "Applicant left the server")
            return await finalize(inter.message, discord.Color.dark_grey(), "Applicant left the server.")
        try:
            await member.add_roles(role, reason=f"Trusted Capper approved by {inter.user}")
        except discord.Forbidden:
            return await inter.followup.send(
                "I can't assign that role. Move the bot's role above Trusted Capper in Server Settings → Roles.",
                ephemeral=True,
            )
        await db.decide(app["id"], "approved", inter.user.id)
        await finalize(inter.message, discord.Color.green(), f"✅ Approved by {inter.user.mention}")
        await dm(member, f"🎉 You've been approved as a **{role.name}** in {inter.guild.name}!")

    @discord.ui.button(label="Deny", style=discord.ButtonStyle.danger, custom_id="tc:deny")
    async def deny(self, inter: discord.Interaction, button: discord.ui.Button):
        app = await db.app_by_message(inter.message.id)
        if not app or app["status"] != "pending":
            return await inter.response.send_message("This application was already handled.", ephemeral=True)
        await inter.response.send_modal(DenyModal(app, inter.message))


class ApplyModal(discord.ui.Modal, title="Trusted Capper Application"):
    source = discord.ui.TextInput(
        label="Where do you track your bets?", max_length=100,
        placeholder="Pikkit, Action Network, Google Sheet, etc.",
    )
    link = discord.ui.TextInput(label="Public tracker / profile link (optional)", required=False, max_length=300)
    notes = discord.ui.TextInput(
        label="Sports you cap + your approach", style=discord.TextStyle.paragraph, required=False, max_length=800
    )

    def __init__(self, record, proof):
        super().__init__()
        self.record = record
        self.proof = proof

    async def on_submit(self, inter: discord.Interaction):
        await inter.response.defer(ephemeral=True, thinking=True)
        rows, skipped = [], 0
        if self.record:
            try:
                text = (await self.record.read()).decode("utf-8-sig")
                rows, skipped = st.parse_csv(text)
            except (UnicodeDecodeError, ValueError) as exc:
                return await inter.followup.send(f"❌ Couldn't read your CSV: {exc}", ephemeral=True)
            if not rows:
                return await inter.followup.send("❌ No usable bets were found in that CSV.", ephemeral=True)

        s = st.summarize(rows)
        dup = await db.duplicates_elsewhere(inter.user.id, [r["hash"] for r in rows]) if rows else 0
        checks = st.evaluate(s, dup)

        app_id = await db.create_application(
            inter.user.id, str(self.source), str(self.link), str(self.notes),
            self.proof.url if self.proof else None,
        )
        if rows:
            await db.add_bets(inter.user.id, app_id, rows)

        # Applications are decided automatically. Staff approval buttons are not part
        # of the normal path; staff can still revoke a role for moderation.
        passed = bool(rows) and all(ok for ok, _ in checks)
        role = inter.guild.get_role(config.ROLE_ID)
        outcome = "not_qualified"
        reason = None
        if passed:
            if role is None:
                reason = "The configured Trusted Capper role does not exist."
            elif inter.guild.me is None or not inter.guild.me.guild_permissions.manage_roles:
                reason = "The bot is missing the Manage Roles permission."
            elif inter.guild.me.top_role <= role:
                reason = "The bot role must be positioned above the Trusted Capper role."
            else:
                try:
                    await inter.user.add_roles(role, reason=f"Automatically approved Trusted Capper application #{app_id}")
                    await db.decide(app_id, "approved", inter.client.user.id if inter.client.user else 0,
                                    "Automatically qualified")
                    outcome = "approved"
                except discord.Forbidden:
                    reason = "Discord rejected the role assignment. Check the bot's Manage Roles permission and role hierarchy."
                except discord.HTTPException:
                    reason = "Discord could not complete the role assignment. Please try again later."
        if outcome != "approved":
            await db.decide(app_id, "denied" if not passed else "pending", 0,
                            reason or "Did not meet all automatic qualification requirements.")

        embed = review_embed(app_id, inter.user, s, checks, str(self.source), str(self.link),
                             str(self.notes), self.proof, skipped)
        if outcome == "approved":
            embed.color = discord.Color.green()
            embed.add_field(name="Automatic decision", value=f"✅ Approved — {role.mention} role assigned.", inline=False)
        elif outcome == "pending":
            embed.color = discord.Color.orange()
            embed.add_field(name="Automatic decision", value=f"⚠️ Qualified, but role assignment needs server configuration: {reason}", inline=False)
        else:
            embed.color = discord.Color.red()
            embed.add_field(name="Automatic decision", value="❌ Not approved — one or more requirements were not met.", inline=False)
        channel = inter.client.get_channel(config.REVIEW_CHANNEL_ID) or await inter.client.fetch_channel(config.REVIEW_CHANNEL_ID)
        files = [await self.record.to_file()] if self.record else []
        msg = await channel.send(embed=embed, files=files)
        await db.set_message(app_id, msg.id)
        if outcome == "approved":
            await inter.followup.send(
                f"🎉 Application #{app_id} approved automatically! You've met the Trusted Capper requirements and received the {role.name} role.",
                ephemeral=True,
            )
        elif outcome == "pending":
            await inter.followup.send(
                f"Your record qualifies, but I couldn't assign the role: {reason} Please contact the server administrator to correct the bot configuration.",
                ephemeral=True,
            )
        else:
            failed = "\\n".join(f"• {label}" for ok, label in checks if not ok)
            await inter.followup.send(
                f"Application #{app_id} was not approved because it did not meet the requirements:\\n{failed}",
                ephemeral=True,
            )


class TCBot(commands.Bot):
    def __init__(self):
        super().__init__(command_prefix=commands.when_mentioned, intents=discord.Intents.default())

    async def setup_hook(self):
        await db.init()
        self.add_view(ReviewView())
        guild = discord.Object(config.GUILD_ID)
        self.tree.copy_global_to(guild=guild)
        await self.tree.sync(guild=guild)

    async def on_ready(self):
        log.info("Logged in as %s", self.user)


bot = TCBot()


@bot.tree.command(name="apply", description="Apply for the Trusted Capper role")
@app_commands.guild_only()
@app_commands.describe(
    record="CSV export of your bet history (date, sport, bet, odds, stake, result)",
    proof="Screenshot of your tracker or sportsbook history",
)
async def apply(inter: discord.Interaction, record: Optional[discord.Attachment] = None,
                proof: Optional[discord.Attachment] = None):
    role = inter.guild.get_role(config.ROLE_ID)
    if role in inter.user.roles:
        return await inter.response.send_message("You already have the Trusted Capper role.", ephemeral=True)
    if await db.pending_for(inter.user.id):
        return await inter.response.send_message("You already have an application under review.", ephemeral=True)
    if not record and not proof:
        return await inter.response.send_message(
            "Attach your bet history CSV (`record`) and/or a screenshot (`proof`). A CSV is strongly preferred.",
            ephemeral=True,
        )
    if record and record.size > MAX_CSV_BYTES:
        return await inter.response.send_message("That CSV is over 2 MB.", ephemeral=True)
    await inter.response.send_modal(ApplyModal(record, proof))


@bot.tree.command(name="record", description="Show a stored betting record")
@app_commands.guild_only()
@app_commands.describe(member="Member to look up (staff only for other members)")
async def record_cmd(inter: discord.Interaction, member: Optional[discord.Member] = None):
    target = member or inter.user
    if target.id != inter.user.id and not is_staff(inter.user):
        return await inter.response.send_message("You can only view your own record.", ephemeral=True)
    bets = await db.bets_for(target.id)
    if not bets:
        return await inter.response.send_message("No bets on file for that member.", ephemeral=True)
    e = discord.Embed(title=f"Record for {target.display_name}", description=stats_text(st.summarize(bets)),
                      color=discord.Color.blurple())
    await inter.response.send_message(embed=e, ephemeral=True)


@bot.tree.command(name="submit-update", description="Trusted Cappers: add newer bets to your stored record")
@app_commands.guild_only()
@app_commands.describe(record="CSV export of your bet history")
async def submit_update(inter: discord.Interaction, record: discord.Attachment):
    role = inter.guild.get_role(config.ROLE_ID)
    if role not in inter.user.roles:
        return await inter.response.send_message("This is for Trusted Cappers only.", ephemeral=True)
    if record.size > MAX_CSV_BYTES:
        return await inter.response.send_message("That CSV is over 2 MB.", ephemeral=True)
    await inter.response.defer(ephemeral=True)
    try:
        rows, skipped = st.parse_csv((await record.read()).decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError) as exc:
        return await inter.followup.send(f"❌ Couldn't read your CSV: {exc}", ephemeral=True)
    dup = await db.duplicates_elsewhere(inter.user.id, [r["hash"] for r in rows])
    if dup:
        channel = bot.get_channel(config.REVIEW_CHANNEL_ID) or await bot.fetch_channel(config.REVIEW_CHANNEL_ID)
        await channel.send(f"⚠️ {inter.user.mention} tried to submit an update containing {dup} bets that already "
                           f"exist in other members' records. Update rejected.")
        return await inter.followup.send("❌ Update rejected: it contains bets already in another member's record. Staff were notified.", ephemeral=True)
    added = await db.add_bets(inter.user.id, None, rows)
    s = st.summarize(await db.bets_for(inter.user.id))
    await inter.followup.send(f"✅ Added {added} new bets ({skipped} rows skipped).\n\n{stats_text(s)}", ephemeral=True)


@bot.tree.command(name="audit", description="Staff: review all Trusted Cappers' stored records")
@app_commands.guild_only()
async def audit(inter: discord.Interaction):
    if not is_staff(inter.user):
        return await inter.response.send_message("Staff only.", ephemeral=True)
    await inter.response.defer(ephemeral=True)
    users = await db.approved_users()
    if not users:
        return await inter.followup.send("No approved Trusted Cappers yet.", ephemeral=True)
    lines = []
    for uid in users:
        s = st.summarize(await db.bets_for(uid))
        flag = "🚩" if s["roi"] < config.AUDIT_MIN_ROI else "✅"
        lines.append(f"{flag} <@{uid}> — {s['units']:+.2f}u | ROI {s['roi']:+.1f}% | {s['settled']} settled | last bet {s['last'] or 'n/a'}")
    e = discord.Embed(title="Trusted Capper audit", description="\n".join(lines)[:4000], color=discord.Color.blurple())
    await inter.followup.send(embed=e, ephemeral=True)


@bot.tree.command(name="revoke", description="Staff: remove the Trusted Capper role from a member")
@app_commands.guild_only()
@app_commands.describe(member="Member to remove", reason="Reason (sent to the member)")
async def revoke(inter: discord.Interaction, member: discord.Member, reason: str):
    if not is_staff(inter.user):
        return await inter.response.send_message("Staff only.", ephemeral=True)
    role = inter.guild.get_role(config.ROLE_ID)
    await member.remove_roles(role, reason=f"Revoked by {inter.user}: {reason}")
    await db.revoke(member.id, inter.user.id, reason)
    await dm(member, f"Your Trusted Capper role was removed.\n**Reason:** {reason}")
    await inter.response.send_message(f"Removed the role from {member.mention}.", ephemeral=True)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    config.validate()
    bot.run(config.TOKEN, log_handler=None)


if __name__ == "__main__":
    main()
