import os
import discord
import wavelink
from discord import app_commands
from discord.ext import commands

class Music(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.node = None
        self.original_messages = {}

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        """Connects to Lavalink node when the bot is ready."""
        if not wavelink.Pool.nodes:
            lavalink_host = os.getenv("LAVALINK_HOST", "127.0.0.1")
            lavalink_port = os.getenv("LAVALINK_PORT", "2333")
            lavalink_password = os.getenv("LAVALINK_PASSWORD", "youshallnotpass")
            print(f"Music Cog connecting to Host: {lavalink_host}, Port: {lavalink_port}, Password: {lavalink_password}")
            nodes = [wavelink.Node(uri=f"http://{lavalink_host}:{lavalink_port}", password=lavalink_password)]
            await wavelink.Pool.connect(client=self.bot, nodes=nodes)

    @commands.Cog.listener()
    async def on_wavelink_node_ready(self, payload: wavelink.NodeReadyEventPayload):
        print(f'Wavelink Node connected: {payload.node!r} | Resumed: {payload.resumed}')

    @commands.Cog.listener()
    async def on_wavelink_track_start(self, payload: wavelink.TrackStartEventPayload):
        player = payload.player
        if not player or not player.guild: return

        original_message = self.original_messages.get(player.guild.id)
        if original_message:
            embed = discord.Embed(title="Now Playing", description=f"[{payload.track.title}]({payload.track.uri})")
            await original_message.edit(embed=embed)

    @commands.Cog.listener()
    async def on_wavelink_track_exception(self, payload: wavelink.TrackExceptionEventPayload):
        player = payload.player
        if not player or not player.guild: return

        print(f"Track exception received for {payload.track.title}: {payload.exception}")
        original_message = self.original_messages.get(player.guild.id)

        # If a YouTube track was blocked by login requirements, automatically fall back to SoundCloud
        track_uri = getattr(payload.track, "uri", "") or ""
        track_source = getattr(payload.track, "source", "") or ""
        if track_source in ("youtube", "youtubemusic") or "youtube.com" in track_uri or "youtu.be" in track_uri:
            print(f"Attempting automatic SoundCloud fallback for {payload.track.title}...")
            try:
                fallback_tracks = await wavelink.Playable.search(payload.track.title, source=wavelink.TrackSource.SoundCloud)
                if fallback_tracks:
                    fallback_track = fallback_tracks[0]
                    await player.play(fallback_track)
                    if original_message:
                        embed = discord.Embed(
                            title="Now Playing (SoundCloud Fallback)",
                            description=f"[{fallback_track.title}]({fallback_track.uri})\n*(YouTube stream required login, playing via SoundCloud)*",
                            color=discord.Color.green()
                        )
                        await original_message.edit(embed=embed)
                    return
            except Exception as e:
                print(f"SoundCloud fallback failed: {e}")

        if original_message:
            exc = payload.exception
            msg = exc.get("message") if isinstance(exc, dict) else str(exc)
            embed = discord.Embed(
                title="⚠️ Playback Error",
                description=f"Could not stream **{payload.track.title}**.\nError: `{msg or 'Audio stream unavailable'}`",
                color=discord.Color.red()
            )
            try:
                await original_message.edit(embed=embed)
            except Exception:
                pass

    @app_commands.command(name="play", description="Plays a song or adds it to the queue.")
    async def play(self, interaction: discord.Interaction, *, query: str):
        """Plays a song or adds it to the queue."""
        await interaction.response.defer()

        # Check user's voice state (using guild voice_states cache as a fallback if interaction.user.voice is None)
        voice_state = interaction.user.voice or interaction.guild.voice_states.get(interaction.user.id)

        if not voice_state or not voice_state.channel:
            return await interaction.followup.send("You must be connected to a voice channel to play music!")

        if not interaction.guild.voice_client:
            vc: wavelink.Player = await voice_state.channel.connect(cls=wavelink.Player)
            # Ensure player is strictly set to normal 1.0x speed
            vc.filters.timescale.set(speed=1.0, pitch=1.0, rate=1.0)
            await vc.set_filters(vc.filters)
        else:
            vc: wavelink.Player = interaction.guild.voice_client

        # Direct links are loaded directly
        if query.startswith(("http://", "https://")):
            tracks = await wavelink.Playable.search(query)
        else:
            tracks = []
            # First try YouTube search for official tracks
            try:
                tracks = await wavelink.Playable.search(query, source=wavelink.TrackSource.YouTube)
            except Exception as e:
                print(f"YouTube search attempt: {e}")

            # If YouTube yields no results or errors, fall back to SoundCloud
            if not tracks:
                try:
                    sc_tracks = await wavelink.Playable.search(query, source=wavelink.TrackSource.SoundCloud)
                    if sc_tracks:
                        # Filter out user-uploaded 'sped up' / 'nightcore' / '2x' tracks unless requested
                        query_lower = query.lower()
                        if not any(k in query_lower for k in ["sped", "speed", "nightcore", "2x"]):
                            filtered = [
                                t for t in sc_tracks
                                if not any(bad in t.title.lower() for bad in ["sped up", "speed up", "nightcore", "2x speed", "2x"])
                            ]
                            tracks = filtered or sc_tracks
                        else:
                            tracks = sc_tracks
                except Exception as e:
                    print(f"SoundCloud search attempt: {e}")

        if not tracks:
            return await interaction.followup.send(f'No tracks found for query: {query}')

        track = tracks[0]
        # Keep original message for the on_wavelink_track_start listener
        self.original_messages[interaction.guild_id] = await interaction.original_response()

        # Enforce normal 1.0x timescale filter if not already set
        if not getattr(vc.filters.timescale, "_payload", None):
            vc.filters.timescale.set(speed=1.0, pitch=1.0, rate=1.0)
            await vc.set_filters(vc.filters)

        if vc.playing or vc.paused:
            await vc.queue.put_wait(track)
            await interaction.followup.send(f'Added **{track.title}** to the queue.')
        else:
            await vc.play(track)
            await interaction.followup.send(f'Now playing: **{track.title}** (1.0x normal speed)')

    @app_commands.command(name="speed", description="Sets or checks the playback speed (e.g. 1.0 for normal speed).")
    @app_commands.describe(multiplier="Speed multiplier: 1.0 (Normal), 0.75, 1.25, 1.5, 2.0")
    @app_commands.choices(multiplier=[
        app_commands.Choice(name="0.5x (Half speed)", value=0.5),
        app_commands.Choice(name="0.75x (Slower)", value=0.75),
        app_commands.Choice(name="1.0x (Normal speed - Default)", value=1.0),
        app_commands.Choice(name="1.25x (Faster)", value=1.25),
        app_commands.Choice(name="1.5x (Fast)", value=1.5),
        app_commands.Choice(name="2.0x (Double speed)", value=2.0),
    ])
    async def speed(self, interaction: discord.Interaction, multiplier: app_commands.Choice[float] | None = None):
        """Sets or checks the playback speed."""
        if not interaction.guild.voice_client:
            return await interaction.response.send_message("I'm not connected to a voice channel.", ephemeral=True)

        vc: wavelink.Player = interaction.guild.voice_client

        if multiplier is None:
            curr = vc.filters.timescale._payload.get("speed", 1.0) if hasattr(vc.filters.timescale, "_payload") else 1.0
            return await interaction.response.send_message(f"🎵 Current playback speed is **{curr}x**.")

        target_speed = multiplier.value
        await interaction.response.defer()
        vc.filters.timescale.set(speed=target_speed, pitch=1.0, rate=1.0)
        await vc.set_filters(vc.filters)

        speed_label = "Normal (1.0x)" if target_speed == 1.0 else f"{target_speed}x"
        await interaction.followup.send(f"⚡ Playback speed set to **{speed_label}**.")

    @app_commands.command(name="stop", description="Stops the current song and clears the queue.")
    async def stop(self, interaction: discord.Interaction):
        """Stops the current song and clears the queue."""
        if not interaction.guild.voice_client:
            return await interaction.response.send_message("I'm not connected to a voice channel.")

        vc: wavelink.Player = interaction.guild.voice_client
        await vc.stop()
        vc.queue.clear()
        await interaction.response.send_message("Stopped playing and cleared the queue.")

    @app_commands.command(name="skip", description="Skips the current song.")
    async def skip(self, interaction: discord.Interaction):
        """Skips the current song."""
        if not interaction.guild.voice_client:
            return await interaction.response.send_message("I'm not connected to a voice channel.")

        vc: wavelink.Player = interaction.guild.voice_client
        if vc.queue.is_empty and not vc.playing:
            return await interaction.response.send_message("No more songs in the queue.")

        await vc.stop()
        await interaction.response.send_message("Skipped the current song.")

    @app_commands.command(name="previous", description="Plays the previous song in the history.")
    async def previous(self, interaction: discord.Interaction):
        """Plays the previous song in the history."""
        if not interaction.guild.voice_client:
            return await interaction.response.send_message("I'm not connected to a voice channel.")

        vc: wavelink.Player = interaction.guild.voice_client
        await interaction.response.defer()

        history_len = len(vc.queue.history)

        if vc.current is not None:
            if history_len < 2:
                return await interaction.followup.send("No previous track in history.")
            
            prev_track = vc.queue.history[-2]
            current_track = vc.current
            
            # Remove current track and previous track from history since they will be played/re-queued
            vc.queue.history.delete(len(vc.queue.history) - 1)
            vc.queue.history.delete(len(vc.queue.history) - 1)

            # Insert current track back to the front of the queue
            vc.queue.put_at(0, current_track)
            
            await vc.play(prev_track)
            await interaction.followup.send(f"⏮️ Playing previous track: **{prev_track.title}**")
        else:
            if history_len < 1:
                return await interaction.followup.send("No previous track in history.")
            
            prev_track = vc.queue.history[-1]
            
            # Remove from history as playing it will add it back
            vc.queue.history.delete(len(vc.queue.history) - 1)
            
            await vc.play(prev_track)
            await interaction.followup.send(f"⏮️ Playing previous track: **{prev_track.title}**")

    @app_commands.command(name="next", description="Plays the next song in the queue (alias to skip).")
    async def next(self, interaction: discord.Interaction):
        """Plays the next song in the queue (alias to skip)."""
        if not interaction.guild.voice_client:
            return await interaction.response.send_message("I'm not connected to a voice channel.")

        vc: wavelink.Player = interaction.guild.voice_client
        if vc.queue.is_empty and not vc.playing:
            return await interaction.response.send_message("No more songs in the queue.")

        await vc.stop()
        await interaction.response.send_message("⏭️ Skipped to the next song.")


    @app_commands.command(name="queue", description="Shows the current song queue.")
    async def queue(self, interaction: discord.Interaction):
        """Shows the current song queue."""
        if not interaction.guild.voice_client:
            return await interaction.response.send_message("I'm not connected to a voice channel.")

        vc: wavelink.Player = interaction.guild.voice_client
        if vc.queue.is_empty:
            return await interaction.response.send_message("The queue is empty.")

        q = vc.queue.copy()
        upcoming = ' '.join(f'**{i+1}.** {t.title}\n' for i, t in enumerate(q))
        embed = discord.Embed(title="Queue", description=upcoming or "Queue is empty.", color=discord.Color.blue())
        await interaction.response.send_message(embed=embed)

    @app_commands.command(name="leave", description="Disconnects the bot from the voice channel.")
    async def leave(self, interaction: discord.Interaction):
        """Disconnects the bot from the voice channel."""
        if not interaction.guild.voice_client:
            return await interaction.response.send_message("I'm not in a voice channel.")

        await interaction.guild.voice_client.disconnect()
        await interaction.response.send_message("Disconnected from voice channel.")

async def setup(bot):
    await bot.add_cog(Music(bot))
