import asyncio
import io
import nextcord
import aiohttp
from nextcord import SlashOption, Interaction
from azoth_commands.helpers import safe_interaction, pack_fields_into_embeds
from constants import DEV_GUILD_ID
from azoth_logic import bulk_apply, bulk_report, content_index, deck_bulk, deck_render, taxonomy


# How many updated items get drawn. Rendering is ~0.7s each on a cold cache, and
# a wall of thumbnails stops being useful well before this.
MAX_RENDERED = 12


async def _send_report(interaction, title, fields, notes=(), touched=None):
    """Reply with what a bulk action actually did: `fields` as embed fields,
    `notes` in the footer, and `touched` -- `(row, kind)` pairs -- drawn as one
    grid image under the last embed.

    Embed fields are what keep a long report readable -- a plain message caps at
    2000 characters and a big insert blows past it. A big report does not fit in
    ONE embed either: fields cap at 1024 characters each but the whole embed caps
    at 6000, and going over is a 400 that loses the entire reply.
    `pack_fields_into_embeds` splits instead of truncating, because a write
    report that silently drops rows is worse than a second message.

    The fields and labels are built in `bulk_report` rather than here so the
    tests can reach them -- command bodies are never executed by the suite.
    """
    fields = list(fields)
    notes = list(notes)

    image = None
    if touched:
        renderable = touched[:MAX_RENDERED]
        try:
            # Blocking: art downloads plus PIL. Off the event loop.
            data = await asyncio.to_thread(
                deck_render.render_grid,
                [r for r, _ in renderable], min(4, len(renderable)), 240,
                [k for _, k in renderable])
            image = nextcord.File(io.BytesIO(data), filename="updated.png")
            if len(touched) > len(renderable):
                notes.append(f"Showing {len(renderable)} of {len(touched)} updated items.")
        except Exception as e:
            fields.append(("Render", f"⚠️ could not render: {e}", False))

    embeds = pack_fields_into_embeds(
        fields,
        title=title,
        colour=0x2ecc71,
        footer=" · ".join(notes) or None,
    )

    # The image rides with the LAST embed, after every field it summarises.
    for embed in embeds[:-1]:
        await interaction.followup.send(embed=embed)
    if image:
        await interaction.followup.send(embed=embeds[-1], file=image)
    else:
        await interaction.followup.send(embed=embeds[-1])


async def _download_payload(json_file):
    """The uploaded attachment, parsed. Returns (payload, error_message)."""
    async with aiohttp.ClientSession() as session:
        async with session.get(json_file.url) as resp:
            try:
                return await resp.json(), None
            except Exception as e:
                return None, f"❌ Uploaded file is not valid JSON: {e}"


def add_misc_commands(cls):

	@nextcord.slash_command(name="bulk_apply", description="Insert, update and add to decks from one JSON file, all or nothing.", guild_ids=[DEV_GUILD_ID])
	@safe_interaction(timeout=60, error_message="❌ Failed to bulk apply.", require_authorized=True)
	async def bulk_apply_cmd(
	    self,
	    interaction: Interaction,
	    json_file: nextcord.Attachment = SlashOption(description="Upload a JSON file", required=True)
	):
	    payload, error = await _download_payload(json_file)
	    if error:
	        return error

	    # One RPC, one transaction, for all three sections (insert, update,
	    # add_to_decks; azoth_logic/bulk_apply.py). A bad record anywhere aborts
	    # the whole payload, so there is no partial state to report -- either
	    # every record applied or none did. Blocking network I/O; off the loop.
	    try:
	        results = await asyncio.to_thread(bulk_apply.apply, payload)
	    except bulk_apply.BulkApplyError as e:
	        return f"❌ Nothing was written — the whole payload was rolled back.\n{e}"

	    content_index.invalidate()
	    taxonomy.invalidate()
	    # Updated items are rendered; new ones are not (see bulk_report.apply_report).
	    fields, notes, touched = bulk_report.apply_report(results)
	    await _send_report(interaction, bulk_report.apply_title(results), fields, notes,
	                       touched=touched)


	cls.bulk_apply_cmd = bulk_apply_cmd


	@nextcord.slash_command(name="bulk_add_to_deck", description="Add many existing cards, aspects or rites to decks using a JSON file.", guild_ids=[DEV_GUILD_ID])
	@safe_interaction(timeout=60, error_message="❌ Failed to bulk add to decks.", require_authorized=True)
	async def bulk_add_to_deck_cmd(
	    self,
	    interaction: Interaction,
	    json_file: nextcord.Attachment = SlashOption(description="Upload a JSON file", required=True)
	):
	    payload, error = await _download_payload(json_file)
	    if error:
	        return error

	    # Resolved in full before anything is written, then one INSERT -- see
	    # azoth_logic/deck_bulk.py. Blocking network I/O; off the loop.
	    try:
	        plan = await asyncio.to_thread(deck_bulk.apply, payload)
	    except deck_bulk.DeckBulkError as e:
	        # A plain reply caps at 2000 characters.
	        return "❌ Nothing was added.\n" + bulk_report.fit(e.lines, 1900)

	    total = sum(len(entry["items"]) for entry in plan)
	    groups = {("deck_contents", name): lines
	              for name, lines in deck_bulk.report_lines(plan).items()}
	    await _send_report(
	        interaction, f"Bulk add to deck — {total} record{'' if total == 1 else 's'}",
	        bulk_report.report_fields(groups),
	        [n for n in (bulk_report.table_note(groups),) if n])


	cls.bulk_add_to_deck_cmd = bulk_add_to_deck_cmd
