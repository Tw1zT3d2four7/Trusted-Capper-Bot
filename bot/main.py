import logging
import sqlite3
from typing import Optional
from datetime import datetime, timedelta, timezone

from aiohttp import web

import discord
from discord import app_commands
from discord.ext import commands

from . import config, db, oauth
from . import stats as st
from .juicereel import JuiceReelClient, JuiceReelError, normalize_settled_bets

log = logging.getLogger("trusted-capper")
MAX_CSV_BYTES = 2 * 1024 * 1024
BRAND_GREEN = discord.Color.from_rgb(0, 255, 72)
BRAND_FOOTER = "POWERED BY: Odds Intelligence"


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
    e = discord.Embed(title=f"Trusted Capper Application #{app_id}", color=BRAND_GREEN)
    e.set_author(name=str(member), icon_url=member.display_avatar.url)
    e.set_footer(text=BRAND_FOOTER)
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
            failed = "\n".join(f"• {label}" for ok, label in checks if not ok)
            await inter.followup.send(
                f"Application #{app_id} was not approved because it did not meet the requirements:\n{failed}",
                ephemeral=True,
            )


class TCBot(commands.Bot):
    def __init__(self):
        super().__init__(command_prefix=commands.when_mentioned, intents=discord.Intents.default())

    async def setup_hook(self):
        await db.init()
        self.add_view(ReviewView())
        self.oauth_runner = None
        self.oauth_manager = None
        if config.juicereel_oauth_configured():
            self.oauth_manager = oauth.JuiceReelOAuth(
                config.JUICEREEL_CLIENT_ID, config.JUICEREEL_CLIENT_SECRET,
                config.OAUTH_REDIRECT_URI,
            )
            app = web.Application(client_max_size=16 * 1024)
            app.router.add_get("/juicereel/callback", self.juicereel_callback)
            self.oauth_runner = web.AppRunner(app, access_log=None)
            await self.oauth_runner.setup()
            site = web.TCPSite(self.oauth_runner, config.OAUTH_HOST, config.OAUTH_PORT)
            await site.start()
            log.info("Juice Reel callback listening on %s:%s", config.OAUTH_HOST, config.OAUTH_PORT)
        guild = discord.Object(config.GUILD_ID)
        self.tree.copy_global_to(guild=guild)
        await self.tree.sync(guild=guild)

    async def close(self):
        if self.oauth_runner:
            await self.oauth_runner.cleanup()
        await super().close()

    async def juicereel_callback(self, request):
        if not self.oauth_manager:
            return web.Response(text="Juice Reel linking is not configured.", status=503)
        if request.query.get("error"):
            return web.Response(text="Authorization was cancelled. Return to Discord and run /apply again.")
        try:
            discord_user_id, tokens = await self.oauth_manager.consume_callback(
                request.query.get("state", ""), request.query.get("code", "")
            )
            scopes = tokens.get("scope", "")
            if isinstance(scopes, list):
                scopes = " ".join(scopes)
            if scopes and "bets.settled.read" not in str(scopes).split():
                raise oauth.OAuthError("Juice Reel did not grant settled-bet history permission.")

            client = JuiceReelClient(config.JUICEREEL_CLIENT_ID, tokens["access_token"])
            profile = await client.get_me()
            raw_bets = await client.settled_bets()
            rows = normalize_settled_bets(raw_bets)
            if not rows:
                raise oauth.OAuthError("No settled betting history was available.")

            guild = self.get_guild(config.GUILD_ID)
            if guild is None:
                raise oauth.OAuthError("The configured Discord server is unavailable.")
            try:
                member = await guild.fetch_member(discord_user_id)
            except discord.NotFound as exc:
                raise oauth.OAuthError("Join the Discord server before applying.") from exc

            expires = datetime.now(timezone.utc) + timedelta(seconds=int(tokens.get("expires_in", 3600)))
            try:
                await db.save_juicereel_account(
                    discord_user_id, int(profile["id"]), str(profile.get("displayName") or "")[:100],
                    oauth.encrypt_token(tokens["access_token"]),
                    oauth.encrypt_token(tokens["refresh_token"]),
                    expires.isoformat(), str(scopes),
                )
            except sqlite3.IntegrityError as exc:
                raise oauth.OAuthError(
                    "This Juice Reel account is already linked to a different Discord user."
                ) from exc
            app_id = await db.create_application(
                discord_user_id, "Juice Reel OAuth-linked history",
                f"Juice Reel account: {str(profile.get('displayName') or 'Connected account')[:100]}",
                "Settled history retrieved through the Juice Reel API.", None,
            )
            await db.add_bets(discord_user_id, app_id, rows)
            summary = st.summarize(rows)
            duplicates = await db.duplicates_elsewhere(
                discord_user_id, [row["hash"] for row in rows]
            )
            checks = st.evaluate(summary, duplicates)
            qualified = all(ok for ok, _ in checks)
            role = guild.get_role(config.ROLE_ID)
            role_error = None
            if qualified:
                if role is None:
                    role_error = "Trusted Capper role is missing."
                elif guild.me is None or not guild.me.guild_permissions.manage_roles:
                    role_error = "Bot is missing Manage Roles permission."
                elif guild.me.top_role <= role:
                    role_error = "Move the bot role above Trusted Capper in Discord role settings."
                else:
                    try:
                        await member.add_roles(role, reason=f"Automatic Juice Reel qualification #{app_id}")
                    except discord.Forbidden:
                        role_error = "Discord denied role assignment; check Manage Roles and role hierarchy."
                    except discord.HTTPException:
                        role_error = "Discord role assignment failed temporarily."

            if qualified and not role_error:
                await db.decide(app_id, "approved", self.user.id if self.user else 0,
                                "Automatically qualified using Juice Reel-linked history.")
                decision = f"✅ Approved — {role.mention} role assigned."
                color = discord.Color.green()
            elif qualified:
                await db.decide(app_id, "pending", 0, role_error)
                decision = f"⚠️ Qualified, but role assignment is blocked: {role_error}"
                color = discord.Color.orange()
            else:
                failed = "; ".join(label for ok, label in checks if not ok)
                await db.decide(app_id, "denied", 0, failed)
                decision = "❌ Not approved — one or more qualification requirements were not met."
                color = discord.Color.red()

            embed = review_embed(
                app_id, member, summary, checks, "Juice Reel (OAuth-linked)",
                str(profile.get("displayName") or "Connected account"),
                "Settled betting history retrieved from Juice Reel.", None, 0,
            )
            embed.color = color
            embed.add_field(name="Automatic decision", value=decision, inline=False)
            channel = self.get_channel(config.REVIEW_CHANNEL_ID) or await self.fetch_channel(config.REVIEW_CHANNEL_ID)
            message = await channel.send(embed=embed, view=ReviewView() if role_error else None)
            await db.set_message(app_id, message.id)

            if qualified and not role_error:
                await dm(member, f"🎉 Your Juice Reel-linked history qualified you as a Trusted Capper in {guild.name}. The role has been assigned.")
                return web.Response(text="Your history was evaluated successfully. You can return to Discord.")
            if role_error:
                await dm(member, f"Your record qualifies, but the server needs to fix role configuration: {role_error}")
                return web.Response(text="Your history qualifies, but Discord role configuration needs attention.")
            await dm(member, "Your application was evaluated but did not meet all Trusted Capper requirements. Check the result in Discord.")
            return web.Response(text="Your history was evaluated. Please return to Discord for the result.")
        except (oauth.OAuthError, JuiceReelError, ValueError, TypeError) as exc:
            log.warning("Juice Reel callback rejected: %s", exc)
            return web.Response(text=str(exc), status=400)
        except Exception:
            log.exception("Unexpected Juice Reel callback processing error")
            return web.Response(text="We could not complete the application. Return to Discord and contact staff.", status=500)

    async def on_ready(self):
        log.info("Logged in as %s", self.user)


bot = TCBot()


@bot.tree.command(name="apply", description="Apply for the Trusted Capper role using Juice Reel")
@app_commands.guild_only()
async def apply(inter: discord.Interaction):
    if not config.juicereel_oauth_configured() or not bot.oauth_manager:
        return await inter.response.send_message(
            "Juice Reel linking is not configured yet. Please try again after the server administrator completes setup.",
            ephemeral=True,
        )
    role = inter.guild.get_role(config.ROLE_ID)
    if role in inter.user.roles:
        return await inter.response.send_message("You already have the Trusted Capper role.", ephemeral=True)
    if await db.pending_for(inter.user.id):
        return await inter.response.send_message("You already have an application under review.", ephemeral=True)
    try:
        link = await bot.oauth_manager.authorization_url(inter.user.id)
    except Exception:
        log.exception("Could not create Juice Reel authorization link")
        return await inter.response.send_message("I couldn't start Juice Reel linking. Please try again later.", ephemeral=True)
    await inter.response.send_message(
        f"**Connect your Juice Reel account to apply.**\\n[Authorize Juice Reel]({link})\\n\\n"
        "Approve read-only access to your settled betting history. The bot evaluates the history automatically. "
        "This authorization link expires after 15 minutes and can only be used once.",
        ephemeral=True,
    )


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
