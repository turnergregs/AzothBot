import asyncio
import functools
import nextcord
import os
import re
import json

from azoth_logic import bulk_report
from dotenv import load_dotenv
load_dotenv()

AUTHORIZED_USER_IDS = set(
	int(uid.strip())
	for uid in os.getenv("AUTHORIZED_USER_IDS", "").split(",")
	if uid.strip().isdigit()
)

# Discord refuses a message over this with a 400, which loses the whole reply.
MAX_MESSAGE_CHARS = 2000


def fit_message(text: str, limit: int = MAX_MESSAGE_CHARS) -> str:
	"""`text` as one Discord message, cut with a note when it is too long.

	A code block cut open is closed again, so the note stays outside it.
	"""
	if len(text) <= limit:
		return text
	note = "\n… (reply cut to fit Discord's limit)"
	kept = text[:limit - len(note) - len("\n```")]
	if kept.count("```") % 2:
		kept += "\n```"
	return kept + note


def update_reply(name: str, before: dict, after: dict) -> str:
	"""What an `/update_*` command changed on one row, as `field: old → new`.

	Never the row itself: `upgrades` and `image_data` alone can pass Discord's
	message limit, and the 400 that followed read as a failed update when the
	write had already landed (2026-12-22).
	"""
	changes = bulk_report.diff(before, after, limit=400)
	if not changes:
		return f"✅ `{name}` already had those values; nothing changed."
	return f"✅ Updated `{name}`:\n" + bulk_report.fit(changes, 1800)


def safe_interaction(timeout=10, error_message="⚠️ Something went wrong.", require_authorized=False):
	def decorator(func):
		@functools.wraps(func)
		async def wrapper(self, interaction: nextcord.Interaction, *args, **kwargs):

			try:
				# Authorization check
				if require_authorized and interaction.user.id not in AUTHORIZED_USER_IDS:
					await interaction.response.send_message(
						"❌ You’re not authorized to use this command.", ephemeral=True
					)
					return

				await interaction.response.defer()

				result = await asyncio.wait_for(
					func(self, interaction, *args, **kwargs),
					timeout=timeout
				)

				if result and isinstance(result, str):
					await interaction.followup.send(fit_message(result))
				elif result is None:
					pass
				else:
					await interaction.followup.send(fit_message(str(result)))

			except asyncio.TimeoutError:
				await interaction.followup.send("⏰ Timed out.")
			except Exception as e:
				await interaction.followup.send(fit_message(f"{error_message}\n```{e}```"))

		return wrapper
	return decorator


# Two DIFFERENT things go missing under assets/card_art/, and they are refreshed
# by different tools. Telling someone to run sync_assets for a missing background
# sends them to a script that cannot produce it.
#
#   borders/ symbols/ fonts/  -> copied out of an azoth checkout by tools/sync_assets.py
#   backgrounds/              -> exported from GODOT, because they are shader output
#                                (tools/BackgroundExportTool.tscn in the azoth repo)
#
# See docs/CARD_RENDERING.md.
SYNC_HINT = "Run `python -m tools.sync_assets --azoth <path>`."
BACKGROUND_HINT = (
	"That one is SHADER OUTPUT -- `sync_assets` cannot produce it. Re-export with:\n"
	"`godot --path <azoth> tools/BackgroundExportTool.tscn -- --out=/tmp/bgs`\n"
	"then copy `/tmp/bgs/*` into `assets/card_art/backgrounds/`."
)


def missing_asset_hint(error: Exception) -> str:
	"""How to restore whichever render asset just came up missing."""
	if "backgrounds" in str(error).replace("\\", "/"):
		return BACKGROUND_HINT
	return SYNC_HINT


# Discord embed limits. A single field caps at 1024 characters, but the WHOLE
# embed caps at 6000 across title + description + every field + footer -- and
# exceeding that is a 400 on send, which loses the entire reply rather than
# truncating it. 24 full fields is ~24k, so a large report has to split.
#
# daily_update.py packs its own report the same way (`_build_update_embeds`); its
# ordering safeguards make it not worth re-plumbing, so the rule lives twice.
MAX_EMBED_CHARS = 5800          # buffer under Discord's 6000
MAX_FIELD_CHARS = 1024
MAX_EMBED_FIELDS = 25


def embed_char_count(embed: nextcord.Embed) -> int:
	"""Everything Discord counts toward the 6000-character embed limit."""
	total = len(embed.title or "") + len(embed.description or "")
	for field in embed.fields:
		total += len(field.name or "") + len(field.value or "")
	if embed.footer:
		total += len(embed.footer.text or "")
	if embed.author:
		total += len(embed.author.name or "")
	return total


def pack_fields_into_embeds(fields, title: str, colour: int, footer: str = None) -> list:
	"""Split (name, value, inline) triples across as many embeds as they need.

	Returns at least one embed. Continuation embeds are titled '<title> (cont.)',
	and the footer goes on the LAST one so it reads as the end of the report.
	"""
	embeds = []
	current = nextcord.Embed(title=title, colour=colour)

	for name, value, inline in fields:
		name = str(name)[:256]
		value = str(value)
		if len(value) > MAX_FIELD_CHARS:
			value = value[:MAX_FIELD_CHARS - 4] + "\n..."

		too_long = embed_char_count(current) + len(name) + len(value) > MAX_EMBED_CHARS
		too_many = len(current.fields) >= MAX_EMBED_FIELDS
		if (too_long or too_many) and current.fields:
			embeds.append(current)
			current = nextcord.Embed(title=f"{title} (cont.)", colour=colour)

		current.add_field(name=name, value=value, inline=inline)

	embeds.append(current)
	if footer:
		embeds[-1].set_footer(text=footer)
	return embeds


def generate_image_filename(name: str, version: int) -> str:
	safe_name = re.sub(r'\W+', '_', name.lower()).strip('_')
	return f"{safe_name}_{version}.png"

def generate_local_filename(name: str) -> str:
	safe_name = re.sub(r'\W+', '_', name.lower()).strip('_')
	return f"{safe_name}.png"

def get_local_image_path(supabase_image_name: str, download_dir: str = "assets/downloaded_images") -> str:
	"""
	Converts a Supabase image name (e.g. 'catalyst_of_anima_2.png') into a local path
	where the image is saved as just 'catalyst_of_anima.png'.
	"""
	match = re.match(r"(.+?)(?:_\d+)?\.png$", supabase_image_name)
	base_name = match.group(1) if match else os.path.splitext(supabase_image_name)[0]
	local_filename = f"{base_name}.png"
	return os.path.join(download_dir, local_filename)


def generate_and_upload_image(obj_data: dict, bucket: str) -> tuple[bool, str | bytes]:
	from azoth_logic.image_generator import generate_image
	from supabase_storage import upload_image
	"""
	Generates and uploads an image for any supported game object type (card, rite, etc.)
	Returns (success: bool, file_path or error string)
	"""

	# Generate image using shared function
	success, image_path = generate_image(obj_data)
	if not success:
		return False, image_path  # this is the error string

	try:
		with open(image_path, "rb") as f:
			image_bytes = f.read()

		return upload_image(obj_data["name"], image_bytes, bucket)

	except Exception as e:
		return False, f"❌ Failed to upload image: {e}"


def record_to_json(record: dict):
	excluded_fields = ["actions", "triggers", "properties"]
	filtered_record = {k: v for k, v in record.items() if k not in excluded_fields}
	return json.dumps(filtered_record, indent=2)


def to_snake_case(s):
	return re.sub(r'\W|^(?=\d)', '_', s).lower().replace(" ", "_")
