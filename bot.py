import logging
import re
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, ChatPermissions
from telegram.ext import (
    Application, CommandHandler, MessageHandler, ChatMemberHandler,
    CallbackQueryHandler, ContextTypes, filters
)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# ─── הגדרות ───────────────────────────────────────────────
BOT_TOKEN = "8739774018:AAElFjbcHPCLpzK8tjcjcSmf-lJo3AyBTdM"

WELCOME_QUESTION = "👋 ברוך הבא! לפני שתוכל לכתוב בקבוצה, ענה בבקשה:\n\n*מאיזה עיר אתה/את?*"
WELCOME_TIMEOUT_MINUTES = 5
PENDING_USERS: dict[int, dict] = {}  # user_id -> {chat_id, message_id}

SPAM_KEYWORDS = [
    "השקעה", "הכנסה פסיבית", "צור קשר פרטי", "רווח מובטח",
    "הזדמנות עסקית", "עשה כסף", "עשי כסף", "תשואה גבוהה",
    "crypto", "bitcoin", "ביטקוין", "נדל\"ן פסיבי"
]
SPAM_LINK_PATTERN = re.compile(r"(https?://|t\.me/|@\w{5,})", re.IGNORECASE)

RESTRICTED_PERMISSIONS = ChatPermissions(
    can_send_messages=False,
    can_send_other_messages=False,
    can_add_web_page_previews=False,
)
FULL_PERMISSIONS = ChatPermissions(
    can_send_messages=True,
    can_send_other_messages=True,
    can_add_web_page_previews=True,
    can_send_polls=True,
)

# ─── כניסת חבר חדש ────────────────────────────────────────
async def handle_new_member(update: Update, context: ContextTypes.DEFAULT_TYPE):
    for member in update.message.new_chat_members:
        if member.is_bot:
            continue

        chat_id = update.message.chat_id
        user_id = member.id

        # הגבלת הרשאות עד לאישור
        try:
            await context.bot.restrict_chat_member(chat_id, user_id, RESTRICTED_PERMISSIONS)
        except Exception as e:
            logger.warning(f"Could not restrict {user_id}: {e}")

        keyboard = [[InlineKeyboardButton("✅ ענה כאן", callback_data=f"ask_{user_id}")]]
        msg = await update.message.reply_text(
            f"שלום [{member.full_name}](tg://user?id={user_id})!\n\n{WELCOME_QUESTION}",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup(keyboard)
        )

        PENDING_USERS[user_id] = {"chat_id": chat_id, "message_id": msg.message_id}

        # טיימר: אם לא ענה תוך X דקות, הוצא
        context.job_queue.run_once(
            kick_unanswered,
            WELCOME_TIMEOUT_MINUTES * 60,
            data={"user_id": user_id, "chat_id": chat_id, "message_id": msg.message_id},
            name=f"kick_{user_id}"
        )


async def kick_unanswered(context: ContextTypes.DEFAULT_TYPE):
    data = context.job.data
    user_id = data["user_id"]
    chat_id = data["chat_id"]
    message_id = data["message_id"]

    if user_id in PENDING_USERS:
        PENDING_USERS.pop(user_id, None)
        try:
            await context.bot.ban_chat_member(chat_id, user_id)
            await context.bot.unban_chat_member(chat_id, user_id)  # כדי שיוכל להצטרף שוב
            await context.bot.edit_message_text(
                "⏰ משתמש לא ענה בזמן והוסר מהקבוצה.",
                chat_id=chat_id,
                message_id=message_id
            )
        except Exception as e:
            logger.warning(f"Could not kick {user_id}: {e}")


# ─── לחיצה על כפתור "ענה כאן" ────────────────────────────
async def button_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    data = query.data
    if not data.startswith("ask_"):
        return

    target_user_id = int(data.split("_")[1])
    clicker_id = query.from_user.id

    if clicker_id != target_user_id:
        await query.answer("זה לא עבורך 😊", show_alert=True)
        return

    context.user_data["awaiting_answer"] = True
    context.user_data["pending_user_id"] = target_user_id

    await query.edit_message_text(
        f"*מאיזה עיר אתה/את?*\n\nכתוב/י תשובה בצ'אט כאן למטה 👇",
        parse_mode="Markdown"
    )


# ─── קבלת תשובה ──────────────────────────────────────────
async def handle_answer(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.message.from_user.id

    if user_id not in PENDING_USERS:
        return  # לא משתמש ממתין

    text = (update.message.text or "").strip()
    if len(text) < 2:
        await update.message.reply_text("אנא כתוב/י תשובה אמיתית 😊")
        return

    # אישור המשתמש
    chat_id = PENDING_USERS[user_id]["chat_id"]
    try:
        await context.bot.restrict_chat_member(chat_id, user_id, FULL_PERMISSIONS)
        await update.message.reply_text(f"✅ תודה! ברוך/ה הבא/ה לקבוצה 🏠")
    except Exception as e:
        logger.warning(f"Could not unrestrict {user_id}: {e}")

    PENDING_USERS.pop(user_id, None)

    # ביטול הטיימר
    jobs = context.job_queue.get_jobs_by_name(f"kick_{user_id}")
    for job in jobs:
        job.schedule_removal()

    # מחק את הודעת השאלה
    try:
        await context.bot.delete_message(chat_id, PENDING_USERS.get(user_id, {}).get("message_id", 0))
    except:
        pass


# ─── סינון ספאם ──────────────────────────────────────────
async def filter_spam(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg or not msg.text:
        return

    user_id = msg.from_user.id
    text = msg.text

    is_spam = False
    reason = ""

    # בדיקת לינקים
    if SPAM_LINK_PATTERN.search(text):
        is_spam = True
        reason = "לינק חיצוני"

    # בדיקת מילות מפתח
    for kw in SPAM_KEYWORDS:
        if kw.lower() in text.lower():
            is_spam = True
            reason = f'מילת ספאם: "{kw}"'
            break

    if is_spam:
        try:
            await msg.delete()
            warning = await context.bot.send_message(
                msg.chat_id,
                f"⚠️ הודעה הוסרה ({reason})."
            )
            # מחק את ההתראה אחרי 10 שניות
            context.job_queue.run_once(
                lambda ctx: ctx.bot.delete_message(msg.chat_id, warning.message_id),
                10
            )
        except Exception as e:
            logger.warning(f"Could not delete spam: {e}")


# ─── פקודת /start ─────────────────────────────────────────
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🤖 בוט הסאבלט פעיל!\n\n"
        "תפקידי:\n"
        "• לאמת חברים חדשים עם שאלת כניסה\n"
        "• לסנן הודעות ספאם ולינקים\n\n"
        "כדי שאעבוד כראוי, תן לי הרשאות אדמין בקבוצה."
    )


# ─── הפעלה ───────────────────────────────────────────────
def main():
    app = Application.builder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(filters.StatusUpdate.NEW_CHAT_MEMBERS, handle_new_member))
    app.add_handler(CallbackQueryHandler(button_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_answer), group=1)
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, filter_spam), group=2)

    logger.info("Bot started")
    app.run_polling()


if __name__ == "__main__":
    main()
