import asyncio
import logging
import os
import time
from typing import Any

import aiohttp
import discord
from discord import app_commands
from dotenv import load_dotenv
from mcstatus import JavaServer

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
log = logging.getLogger("mc-bot")


def env_int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    return int(raw) if raw else default


DISCORD_TOKEN = os.getenv("DISCORD_TOKEN", "").strip()
DISCORD_GUILD_ID = os.getenv("DISCORD_GUILD_ID", "").strip()
DISCORD_NOTIFY_CHANNEL_ID = os.getenv("DISCORD_NOTIFY_CHANNEL_ID", "").strip()

PTERO_PANEL_URL = os.getenv("PTERO_PANEL_URL", "https://panel.example.com").rstrip("/")
PTERO_SERVER_ID = os.getenv("PTERO_SERVER_ID", "").strip()
PTERO_API_KEY = os.getenv("PTERO_API_KEY", "").strip()

MC_HOST = os.getenv("MC_HOST", "localhost").strip()
MC_PORT = env_int("MC_PORT", 25565)
MC_VERSION = os.getenv("MC_VERSION", "26.3").strip()

CHECK_INTERVAL_SECONDS = env_int("CHECK_INTERVAL_SECONDS", 60)
STARTUP_GRACE_SECONDS = env_int("STARTUP_GRACE_SECONDS", 300)
IDLE_SHUTDOWN_MINUTES = env_int("IDLE_SHUTDOWN_MINUTES", 15)


class PterodactylClient:
    """Minimal async client for Pterodactyl Client API."""

    def __init__(self, panel_url: str, server_id: str, api_key: str) -> None:
        self.base_url = f"{panel_url}/api/client/servers/{server_id}"
        self.headers = {
            "Authorization": f"Bearer {api_key}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        self._session: aiohttp.ClientSession | None = None

    async def session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            timeout = aiohttp.ClientTimeout(total=15)
            self._session = aiohttp.ClientSession(headers=self.headers, timeout=timeout)
        return self._session

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()

    async def get_resources(self) -> dict[str, Any]:
        sess = await self.session()
        async with sess.get(f"{self.base_url}/resources") as resp:
            resp.raise_for_status()
            data = await resp.json()
            return data["attributes"]

    async def send_power(self, signal: str) -> None:
        sess = await self.session()
        async with sess.post(f"{self.base_url}/power", json={"signal": signal}) as resp:
            resp.raise_for_status()

    async def send_command(self, command: str) -> None:
        sess = await self.session()
        async with sess.post(f"{self.base_url}/command", json={"command": command}) as resp:
            resp.raise_for_status()


class MinecraftBot(discord.Client):
    """Discord bot for starting/monitoring a Pterodactyl Minecraft server."""

    def __init__(self) -> None:
        intents = discord.Intents.default()
        super().__init__(intents=intents)
        self.tree = app_commands.CommandTree(self)
        self.ptero = PterodactylClient(PTERO_PANEL_URL, PTERO_SERVER_ID, PTERO_API_KEY)
        self.empty_since: float | None = None
        self._monitor_task: asyncio.Task[None] | None = None

    async def setup_hook(self) -> None:
        if DISCORD_GUILD_ID:
            guild = discord.Object(id=int(DISCORD_GUILD_ID))
            self.tree.copy_global_to(guild=guild)
            await self.tree.sync(guild=guild)
            log.info("Synced slash commands to guild %s", DISCORD_GUILD_ID)
        else:
            await self.tree.sync()
            log.info("Synced global slash commands")

        self._monitor_task = asyncio.create_task(self.auto_shutdown_loop())

    async def close(self) -> None:
        if self._monitor_task:
            self._monitor_task.cancel()
        await self.ptero.close()
        await super().close()

    async def ping_minecraft(self) -> dict[str, Any] | None:
        try:
            server = JavaServer(MC_HOST, MC_PORT, timeout=5)
            status = await server.async_status()
            players_sample = [p.name for p in (status.players.sample or [])]
            return {
                "online": status.players.online,
                "max": status.players.max,
                "players": players_sample,
                "latency_ms": round(status.latency, 1),
            }
        except Exception:
            return None

    async def build_status_embed(self) -> tuple[discord.Embed, str]:
        attrs = await self.ptero.get_resources()
        state = attrs.get("current_state", "unknown")
        res = attrs.get("resources", {})
        ram_mb = res.get("memory_bytes", 0) / (1024 * 1024)
        cpu_pct = res.get("cpu_absolute", 0.0)

        color = discord.Color.green() if state == "running" else discord.Color.red()
        if state in ("starting", "stopping"):
            color = discord.Color.orange()

        embed = discord.Embed(title="Minecraft Server Status", color=color)
        embed.add_field(name="Status", value=f"`{state}`", inline=True)
        embed.add_field(name="Alamat", value=f"`{MC_HOST}:{MC_PORT}`", inline=True)
        embed.add_field(name="Versi", value=f"`{MC_VERSION}`", inline=True)
        embed.add_field(
            name="Resource",
            value=f"RAM `{ram_mb:.0f} MB` | CPU `{cpu_pct:.1f}%`",
            inline=False,
        )

        if state == "running":
            mc = await self.ping_minecraft()
            if mc is not None:
                names = ", ".join(mc["players"]) if mc["players"] else "-"
                embed.add_field(
                    name="Players",
                    value=f"`{mc['online']}/{mc['max']}` ({names})",
                    inline=False,
                )
                if self.empty_since is not None:
                    remaining = max(
                        0.0,
                        IDLE_SHUTDOWN_MINUTES - (time.monotonic() - self.empty_since) / 60.0,
                    )
                    embed.add_field(
                        name="Auto-Shutdown",
                        value=f"Kosong — mati otomatis dalam ~`{remaining:.1f}` menit",
                        inline=False,
                    )
            else:
                embed.add_field(
                    name="Minecraft Ping",
                    value="Sedang booting / belum merespons",
                    inline=False,
                )
        return embed, state

    async def notify(self, message: str) -> None:
        if not DISCORD_NOTIFY_CHANNEL_ID:
            return
        channel = self.get_channel(int(DISCORD_NOTIFY_CHANNEL_ID))
        if channel is None:
            try:
                channel = await self.fetch_channel(int(DISCORD_NOTIFY_CHANNEL_ID))
            except Exception as exc:
                log.warning("Failed to fetch notify channel: %s", exc)
                return
        if isinstance(channel, discord.abc.Messageable):
            await channel.send(message)

    async def auto_shutdown_loop(self) -> None:
        await self.wait_until_ready()
        log.info(
            "Auto-shutdown monitor started (interval=%ss, grace=%ss, idle=%sm)",
            CHECK_INTERVAL_SECONDS,
            STARTUP_GRACE_SECONDS,
            IDLE_SHUTDOWN_MINUTES,
        )
        while not self.is_closed():
            try:
                attrs = await self.ptero.get_resources()
                state = attrs.get("current_state", "unknown")
                uptime_ms = attrs.get("resources", {}).get("uptime", 0)

                if state != "running":
                    self.empty_since = None
                    await self.change_presence(
                        activity=discord.Activity(
                            type=discord.ActivityType.watching,
                            name=f"Server {state.capitalize()}",
                        )
                    )
                else:
                    mc = await self.ping_minecraft()
                    if mc is None:
                        await self.change_presence(
                            activity=discord.Activity(
                                type=discord.ActivityType.watching,
                                name="Server Starting...",
                            )
                        )
                    else:
                        online = mc["online"]
                        max_p = mc["max"]
                        await self.change_presence(
                            activity=discord.Game(name=f"Minecraft ({online}/{max_p})")
                        )

                        if online > 0:
                            self.empty_since = None
                        elif uptime_ms < STARTUP_GRACE_SECONDS * 1000:
                            self.empty_since = None
                        else:
                            now = time.monotonic()
                            if self.empty_since is None:
                                self.empty_since = now
                                log.info("Server empty; starting idle timer")
                            else:
                                elapsed_min = (now - self.empty_since) / 60.0
                                if elapsed_min >= IDLE_SHUTDOWN_MINUTES:
                                    log.info(
                                        "Server empty for %.1f min; stopping server",
                                        elapsed_min,
                                    )
                                    await self.ptero.send_power("stop")
                                    self.empty_since = None
                                    await self.notify(
                                        f"Server dimatikan otomatis karena kosong selama {IDLE_SHUTDOWN_MINUTES} menit. "
                                        "Ketik `/start` untuk menyalakan lagi."
                                    )
            except asyncio.CancelledError:
                break
            except Exception as exc:
                log.warning("Monitor loop error: %s", exc)

            await asyncio.sleep(CHECK_INTERVAL_SECONDS)


class StatusView(discord.ui.View):
    """Interactive buttons attached to /status."""

    def __init__(self, state: str) -> None:
        super().__init__(timeout=300)
        self.start_btn.disabled = state in ("running", "starting")
        self.restart_btn.disabled = state in ("offline", "stopping")

    @discord.ui.button(label="Start", style=discord.ButtonStyle.success)
    async def start_btn(self, interaction: discord.Interaction, _: discord.ui.Button[Any]) -> None:
        await interaction.response.defer(ephemeral=True)
        attrs = await bot.ptero.get_resources()
        if attrs.get("current_state") == "offline":
            await bot.ptero.send_power("start")
            bot.empty_since = None
            await interaction.followup.send(
                f"Menyalakan server... Join sebentar lagi di `{MC_HOST}:{MC_PORT}`.",
                ephemeral=True,
            )
        else:
            await interaction.followup.send("Server tidak dalam kondisi offline.", ephemeral=True)

    @discord.ui.button(label="Restart", style=discord.ButtonStyle.danger)
    async def restart_btn(self, interaction: discord.Interaction, _: discord.ui.Button[Any]) -> None:
        await interaction.response.defer(ephemeral=True)
        await bot.ptero.send_power("restart")
        bot.empty_since = None
        await interaction.followup.send("Perintah **restart** dikirim ke server.", ephemeral=True)

    @discord.ui.button(label="Refresh", style=discord.ButtonStyle.secondary)
    async def refresh_btn(self, interaction: discord.Interaction, _: discord.ui.Button[Any]) -> None:
        await interaction.response.defer()
        embed, state = await bot.build_status_embed()
        await interaction.edit_original_response(embed=embed, view=StatusView(state))


bot = MinecraftBot()


@bot.event
async def on_ready() -> None:
    log.info("Logged in as %s (id=%s)", bot.user, bot.user.id if bot.user else "?")


@bot.tree.command(name="start", description="Nyalakan server Minecraft")
async def start_cmd(interaction: discord.Interaction) -> None:
    await interaction.response.defer(thinking=True)
    try:
        attrs = await bot.ptero.get_resources()
        state = attrs.get("current_state", "unknown")

        if state == "running":
            await interaction.followup.send(
                f"Server sudah **running**! Join di `{MC_HOST}:{MC_PORT}`."
            )
            return

        if state == "starting":
            await interaction.followup.send(
                f"Server sedang dalam proses **starting**, tunggu sebentar lalu join `{MC_HOST}:{MC_PORT}`."
            )
            return

        if state == "stopping":
            await interaction.followup.send(
                "Server sedang **stopping**, coba `/start` lagi beberapa detik lagi."
            )
            return

        await bot.ptero.send_power("start")
        bot.empty_since = None
        await interaction.followup.send(
            f"Menyalakan server... Tunggu ~15-30 detik sampai siap di `{MC_HOST}:{MC_PORT}`."
        )

        for _ in range(18):
            await asyncio.sleep(5)
            mc = await bot.ping_minecraft()
            if mc is not None:
                await interaction.edit_original_response(
                    content=f"Server **ONLINE** dan siap dimainkan! Join di `{MC_HOST}:{MC_PORT}`."
                )
                return
    except Exception as exc:
        log.exception("Failed /start")
        await interaction.followup.send(f"Gagal menyalakan server: `{exc}`")


@bot.tree.command(name="restart", description="Restart server Minecraft")
async def restart_cmd(interaction: discord.Interaction) -> None:
    await interaction.response.defer(thinking=True)
    try:
        await bot.ptero.send_power("restart")
        bot.empty_since = None
        await interaction.followup.send(
            f"Perintah **restart** dikirim. Tunggu ~15-30 detik lalu join di `{MC_HOST}:{MC_PORT}`."
        )
    except Exception as exc:
        log.exception("Failed /restart")
        await interaction.followup.send(f"Gagal restart server: `{exc}`")


@bot.tree.command(name="stop", description="Matikan server Minecraft secara manual")
async def stop_cmd(interaction: discord.Interaction) -> None:
    await interaction.response.defer(thinking=True)
    try:
        attrs = await bot.ptero.get_resources()
        state = attrs.get("current_state", "unknown")
        if state == "offline":
            await interaction.followup.send("Server sudah **offline**.")
            return
        await bot.ptero.send_power("stop")
        bot.empty_since = None
        await interaction.followup.send("Perintah **stop** dikirim ke server.")
    except Exception as exc:
        log.exception("Failed /stop")
        await interaction.followup.send(f"Gagal mematikan server: `{exc}`")


@bot.tree.command(name="status", description="Cek status dan jumlah player server Minecraft")
async def status_cmd(interaction: discord.Interaction) -> None:
    await interaction.response.defer(thinking=True)
    try:
        embed, state = await bot.build_status_embed()
        await interaction.followup.send(embed=embed, view=StatusView(state))
    except Exception as exc:
        log.exception("Failed /status")
        await interaction.followup.send(f"Gagal cek status: `{exc}`")


@bot.tree.command(name="players", description="Lihat daftar player yang sedang online")
async def players_cmd(interaction: discord.Interaction) -> None:
    await interaction.response.defer(thinking=True)
    try:
        attrs = await bot.ptero.get_resources()
        state = attrs.get("current_state", "unknown")
        if state != "running":
            await interaction.followup.send(
                f"Server sedang **{state}**. Ketik `/start` untuk menyalakan."
            )
            return

        mc = await bot.ping_minecraft()
        if mc is None:
            await interaction.followup.send("Server sedang booting, coba lagi beberapa detik.")
            return

        if mc["online"] == 0:
            await interaction.followup.send(f"Belum ada player online (`0/{mc['max']}`).")
            return

        names = ", ".join(f"`{name}`" for name in mc["players"]) if mc["players"] else "(nama disembunyikan)"
        await interaction.followup.send(
            f"Player online (`{mc['online']}/{mc['max']}`): {names}"
        )
    except Exception as exc:
        log.exception("Failed /players")
        await interaction.followup.send(f"Gagal cek player: `{exc}`")


@bot.tree.command(name="ip", description="Tampilkan alamat IP & versi server Minecraft")
async def ip_cmd(interaction: discord.Interaction) -> None:
    await interaction.response.send_message(
        f"**Alamat Server:** `{MC_HOST}:{MC_PORT}`\n"
        f"**Versi:** Minecraft Java `{MC_VERSION}` *(Vanilla/client biasa bisa langsung join tanpa mod)*"
    )


@bot.tree.command(name="say", description="Kirim pesan ke chat in-game server Minecraft")
@app_commands.describe(pesan="Pesan yang akan ditampilkan di chat dalam game")
async def say_cmd(interaction: discord.Interaction, pesan: str) -> None:
    await interaction.response.defer(thinking=True)
    try:
        attrs = await bot.ptero.get_resources()
        if attrs.get("current_state") != "running":
            await interaction.followup.send("Server sedang tidak running, pesan tidak terkirim.")
            return

        clean_msg = pesan.replace("\r", " ").replace("\n", " ").strip()[:200]
        if not clean_msg:
            await interaction.followup.send("Pesan kosong.")
            return

        sender = interaction.user.display_name.replace("\r", "").replace("\n", "")
        await bot.ptero.send_command(f"say [{sender}] {clean_msg}")
        await interaction.followup.send(f"Terkirim ke in-game chat: `[{sender}] {clean_msg}`")
    except Exception as exc:
        log.exception("Failed /say")
        await interaction.followup.send(f"Gagal mengirim pesan: `{exc}`")


def main() -> None:
    missing = [
        name
        for name, val in [
            ("DISCORD_TOKEN", DISCORD_TOKEN),
            ("PTERO_API_KEY", PTERO_API_KEY),
            ("PTERO_SERVER_ID", PTERO_SERVER_ID),
        ]
        if not val
    ]
    if missing:
        raise SystemExit(f"Missing required environment variables: {', '.join(missing)}")

    bot.run(DISCORD_TOKEN, log_handler=None)


if __name__ == "__main__":
    main()
