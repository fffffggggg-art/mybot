import asyncio
import logging
import random
import os
import re
from datetime import datetime

import aiosqlite
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandStart, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import StatesGroup, State
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    Message, CallbackQuery, PreCheckoutQuery, LabeledPrice,
    ReplyKeyboardMarkup, KeyboardButton, InlineKeyboardMarkup,
    InlineKeyboardButton, SuccessfulPayment,
)

# НАСТРОЙКИ
BOT_TOKEN = os.getenv("BOT_TOKEN")
CHANNEL_ID = "@osintmech" # Твой канал
DB_PATH = "users.db"

TASK_REQUIRED = {"task_3": 3, "task_5": 5, "task_10": 10}
TASK_REWARDS = {"task_3": 2, "task_5": 3, "task_10": 5}
BUY_PACKAGES = {"buy_5": 5, "buy_15": 15, "buy_50": 50}
BUY_PRICES = {"buy_5": 50, "buy_15": 120, "buy_50": 350}
PROMO_CODES = ["Dfjdnuiskmwgu", "sbhhHheb826", "Fgsje883ksh"]

bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
dp = Dispatcher(storage=MemoryStorage())
router = Router()
dp.include_router(router)

_bot_username = None

# --- БАЗА ДАННЫХ ---
async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                balance INTEGER DEFAULT 0,
                bonus_claimed BOOLEAN DEFAULT FALSE,
                referrer_id INTEGER,
                referrals_count INTEGER DEFAULT 0,
                ref_free_earned INTEGER DEFAULT 0,
                task_3 BOOLEAN DEFAULT FALSE,
                task_5 BOOLEAN DEFAULT FALSE,
                task_10 BOOLEAN DEFAULT FALSE,
                promo_used TEXT DEFAULT ''
            )
        """)
        # Миграция для старой базы (добавляем колонку, если её нет)
        try:
            await db.execute("ALTER TABLE users ADD COLUMN promo_used TEXT DEFAULT ''")
        except Exception:
            pass
        await db.commit()

async def get_or_create_user(user_id: int, referrer_id: int = None):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT 1 FROM users WHERE user_id = ?", (user_id,)) as cur:
            if await cur.fetchone() is not None: return
        if referrer_id:
            async with db.execute("SELECT 1 FROM users WHERE user_id = ?", (referrer_id,)) as cur:
                if await cur.fetchone() is None: referrer_id = None
        await db.execute("INSERT INTO users (user_id, referrer_id) VALUES (?, ?)", (user_id, referrer_id))
        if referrer_id:
            await db.execute("UPDATE users SET referrals_count = referrals_count + 1 WHERE user_id = ?", (referrer_id,))
        await db.commit()

async def get_user_data(user_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT balance, bonus_claimed, referrer_id, referrals_count, ref_free_earned, task_3, task_5, task_10, promo_used FROM users WHERE user_id = ?",
            (user_id,),
        ) as cur:
            row = await cur.fetchone()
    if not row: return None
    return {
        "balance": row[0], "bonus_claimed": bool(row[1]), "referrer_id": row[2],
        "referrals_count": row[3], "ref_free_earned": row[4],
        "task_3": bool(row[5]), "task_5": bool(row[6]), "task_10": bool(row[7]),
        "promo_used": row[8]
    }

async def update_balance(user_id: int, amount: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE users SET balance = balance + ? WHERE user_id = ?", (amount, user_id))
        await db.commit()

async def try_spend_balance(user_id: int, amount: int) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("UPDATE users SET balance = balance - ? WHERE user_id = ? AND balance >= ?", (amount, user_id, amount))
        await db.commit()
        return cur.rowcount > 0

async def set_bonus_claimed(user_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE users SET bonus_claimed = TRUE WHERE user_id = ?", (user_id,))
        await db.commit()

async def increment_ref_free_earned(user_id: int, amount: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE users SET ref_free_earned = ref_free_earned + ? WHERE user_id = ?", (amount, user_id))
        await db.commit()

async def set_task_completed(user_id: int, task: str):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(f"UPDATE users SET {task} = TRUE WHERE user_id = ?", (user_id,))
        await db.commit()

async def get_bot_username() -> str:
    global _bot_username
    if _bot_username is None:
        me = await bot.get_me()
        _bot_username = me.username
    return _bot_username

# --- ПРОВЕРКА ПОДПИСКИ ---
async def check_sub(user_id: int) -> bool:
    try:
        member = await bot.get_chat_member(chat_id=CHANNEL_ID, user_id=user_id)
        return member.status in ['creator', 'administrator', 'member']
    except Exception as e:
        logging.error(f"Ошибка проверки подписки: {e}")
        return False

async def send_sub_message(message: Message):
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📢 Подписаться на канал", url=f"https://t.me/{CHANNEL_ID.replace('@', '')}")],
        [InlineKeyboardButton(text="✅ Я подписался", callback_data="check_sub")]
    ])
    await message.answer("⚠️ <b>Для использования бота необходимо подписаться на наш канал!</b>\n\nПосле подписки нажмите кнопку «Я подписался».", reply_markup=kb)

@router.callback_query(F.data == "check_sub")
async def check_sub_callback(callback: CallbackQuery):
    if await check_sub(callback.from_user.id):
        await callback.message.delete()
        await cmd_start_logic(callback.message, callback.from_user.id)
    else:
        await callback.answer("Вы еще не подписались на канал!", show_alert=True)


# --- КОМАНДЫ И ХЕНДЛЕРЫ ---
async def cmd_start_logic(message: Message, user_id: int):
    keyboard = ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="🔍 Пробить (Anti-Scam)"), KeyboardButton(text="🦠 Проверить ссылку")],
            [KeyboardButton(text="🎁 Бонус +2 запроса"), KeyboardButton(text="📋 Задания")],
            [KeyboardButton(text="🎰 Попытать удачу"), KeyboardButton(text="💳 Купить запросы")],
            [KeyboardButton(text="👤 Профиль")]
        ], resize_keyboard=True,
    )
    await message.answer("Добро пожаловать! Выберите действие:", reply_markup=keyboard)

@router.message(CommandStart())
async def cmd_start(message: Message, command: CommandObject):
    user_id = message.from_user.id
    if not await check_sub(user_id):
        await send_sub_message(message)
        return

    referrer_id = None
    if command.args:
        try:
            ref_id = int(command.args)
            if ref_id != user_id: referrer_id = ref_id
        except ValueError: pass
    await get_or_create_user(user_id, referrer_id)
    await cmd_start_logic(message, user_id)

# --- ПРОМОКОДЫ ---
class PromoState(StatesGroup):
    waiting_for_code = State()

@router.message(Command("promo"))
async def promo_handler(message: Message, state: FSMContext):
    if not await check_sub(message.from_user.id): return await send_sub_message(message)
    await message.answer("Введите ваш промокод:")
    await state.set_state(PromoState.waiting_for_code)

@router.message(PromoState.waiting_for_code)
async def promo_code_entered(message: Message, state: FSMContext):
    code = message.text.strip()
    user_id = message.from_user.id
    data = await get_user_data(user_id)
    
    if code not in PROMO_CODES:
        await message.answer("❌ Неверный промокод.")
        await state.clear()
        return
        
    if code in (data["promo_used"] or ""):
        await message.answer("❌ Вы уже использовали этот промокод.")
        await state.clear()
        return

    # Начисляем
    await update_balance(user_id, 5)
    new_promo_str = (data["promo_used"] or "") + code + ","
    
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE users SET promo_used = ? WHERE user_id = ?", (new_promo_str, user_id))
        await db.commit()

    await message.answer("✅ Промокод успешно активирован! Вам начислено <b>5 запросов</b>.")
    await state.clear()

# --- АНТИ-СКАМ ПРОБИВ (/as) ---
@router.message(F.text == "🔍 Пробить (Anti-Scam)")
async def probe_info(message: Message):
    if not await check_sub(message.from_user.id): return await send_sub_message(message)
    await message.answer("🕵️‍♂️ <b>Anti-Scam Система</b>\n\nЧтобы пробить данные, введите команду:\n<code>/as @юзернейм</code> или <code>/as номер_телефона</code>")

@router.message(Command("as"))
async def as_handler(message: Message, command: CommandObject):
    if not await check_sub(message.from_user.id): return await send_sub_message(message)
    if not command.args:
        return await message.answer("Введите данные после команды. Пример: <code>/as @username</code>")

    user_id = message.from_user.id
    if not await try_spend_balance(user_id, 1):
        return await message.answer("У вас недостаточно запросов. Пополните баланс.")

    target = command.args
    # Имитация базы данных (всегда "не найдено", кроме тестового)
    status = "❌ Не найдено в открытых базах" 
    if target.lower() == "@test":
        status = "✅ Найдено (Тестовый профиль)"

    report = (
        f"🛡️ <b>Anti-Scam Отчет по цели:</b> <code>{target}</code>\n\n"
        f"👤 <b>ФИО:</b> {status}\n"
        f"🚗 <b>Номер машины:</b> {status}\n"
        f"📱 <b>Номер телефона:</b> {status}\n"
        f"📄 <b>ИНН:</b> {status}\n"
        f"🏙 <b>Город:</b> {status}\n\n"
        f"💳 <i>Списано 1 запрос.</i>"
    )
    await message.answer(report)

# --- ПРОВЕРКА ССЫЛОК ---
@router.message(F.text == "🦠 Проверить ссылку")
async def link_info(message: Message):
    if not await check_sub(message.from_user.id): return await send_sub_message(message)
    await message.answer("🦠 Отправьте мне ссылку для проверки на вирусы и фишинг (например: <code>https://example.com</code>)")

@router.message(F.text.regexp(r'https?://[^\s]+'))
async def link_checker(message: Message):
    if not await check_sub(message.from_user.id): return await send_sub_message(message)
    url = message.text.strip()
    
    user_id = message.from_user.id
    if not await try_spend_balance(user_id, 1):
        return await message.answer("У вас недостаточно запросов для проверки ссылки. Пополните баланс.")

    # Имитация проверки (анализ расширений)
    is_bad = any(ext in url.lower() for ext in ['.exe', '.apk', '.scr', '.bat'])
    
    if is_bad:
        result = "🔴 <b>ОПАСНО!</b> Ссылка ведет на потенциально опасный файл. Не скачивайте его."
    elif "bit.ly" in url or "clck.ru" in url:
        result = "🟡 <b>ПОДОЗРИТЕЛЬНО.</b> Сокращенная ссылка. Скрывает реальный адрес."
    else:
        result = "🟢 <b>БЕЗОПАСНО.</b> Явных угроз не обнаружено."

    await message.answer(f"🛡️ <b>Результат проверки:</b>\n<code>{url}</code>\n\n{result}\n\n<i>Списано 1 запрос.</i>")


# --- ОСТАЛЬНОЙ ФУНКЦИОНАЛ (Бонусы, Задания, Профиль, Оплата) ---
@router.message(F.text == "🎁 Бонус +2 запроса")
async def bonus_handler(message: Message):
    if not await check_sub(message.from_user.id): return await send_sub_message(message)
    user_id = message.from_user.id
    data = await get_user_data(user_id)
    if data["bonus_claimed"]: return await message.answer("Вы уже забирали стартовый бонус")
    await update_balance(user_id, 2)
    await set_bonus_claimed(user_id)
    await message.answer("Начислено 2 запроса!")

@router.message(F.text == "📋 Задания")
async def tasks_handler(message: Message):
    if not await check_sub(message.from_user.id): return await send_sub_message(message)
    data = await get_user_data(message.from_user.id)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"{'✅' if data['task_3'] else '⬜'} Пригласить 3 друга (+2)", callback_data="task_3")],
        [InlineKeyboardButton(text=f"{'✅' if data['task_5'] else '⬜'} Пригласить 5 друзей (+3)", callback_data="task_5")],
        [InlineKeyboardButton(text=f"{'✅' if data['task_10'] else '⬜'} Пригласить 10 друзей (+5)", callback_data="task_10")],
    ])
    await message.answer(f"👥 Вы пригласили {data['referrals_count']} друзей.\n\nВыберите задание:", reply_markup=kb)

@router.callback_query(F.data.startswith("task_"))
async def task_callback(callback: CallbackQuery):
    task = callback.data
    if task not in TASK_REWARDS: return await callback.answer()
    user_id = callback.from_user.id
    data = await get_user_data(user_id)
    if data[task]: return await callback.answer("Уже выполнено", show_alert=True)
    if data["referrals_count"] < TASK_REQUIRED[task]:
        return await callback.answer(f"Нужно пригласить {TASK_REQUIRED[task]} друзей", show_alert=True)
    
    await update_balance(user_id, TASK_REWARDS[task])
    await increment_ref_free_earned(user_id, TASK_REWARDS[task])
    await set_task_completed(user_id, task)
    await callback.answer(f"Начислено {TASK_REWARDS[task]} запросов!", show_alert=True)

@router.message(F.text == "🎰 Попытать удачу")
async def roulette_handler(message: Message):
    if not await check_sub(message.from_user.id): return await send_sub_message(message)
    await message.answer_invoice(
        title="Рулетка", description="Шанс выиграть 2 запроса — 30%.",
        payload="roulette", provider_token="", currency="XTR", prices=[LabeledPrice(label="Рулетка", amount=10)]
    )

@router.message(F.text == "💳 Купить запросы")
async def buy_handler(message: Message):
    if not await check_sub(message.from_user.id): return await send_sub_message(message)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="5 запросов — 50 ⭐️", callback_data="buy_5")],
        [InlineKeyboardButton(text="15 запросов — 120 ⭐️", callback_data="buy_15")],
        [InlineKeyboardButton(text="50 запросов — 350 ⭐️", callback_data="buy_50")],
    ])
    await message.answer("Выберите пакет:", reply_markup=kb)

@router.callback_query(F.data.startswith("buy_"))
async def buy_callback(callback: CallbackQuery):
    payload = callback.data
    if payload not in BUY_PACKAGES: return await callback.answer()
    count, stars = BUY_PACKAGES[payload], BUY_PRICES[payload]
    await callback.bot.send_invoice(chat_id=callback.from_user.id, title=f"Покупка {count} запросов", description=f"Пакет запросов: {count} шт.", payload=payload, provider_token="", currency="XTR", prices=[LabeledPrice(label=f"{count} запросов", amount=stars)])
    await callback.answer()

@router.message(F.text == "👤 Профиль")
async def profile_handler(message: Message):
    if not await check_sub(message.from_user.id): return await send_sub_message(message)
    data = await get_user_data(message.from_user.id)
    username = await get_bot_username()
    text = (f"👤 Ваш профиль\n\n🆔 ID: {message.from_user.id}\n💰 Баланс запросов: {data['balance']}\n"
            f"🎁 Бонус: {'получен' if data['bonus_claimed'] else 'не получен'}\n"
            f"👥 Рефералов: {data['referrals_count']}\n"
            f"🔗 Ссылка: https://t.me/{username}?start={message.from_user.id}")
    await message.answer(text)

@router.pre_checkout_query()
async def pre_checkout_handler(pre_checkout_query: PreCheckoutQuery):
    if pre_checkout_query.invoice_payload == "roulette" or pre_checkout_query.invoice_payload in BUY_PACKAGES:
        await pre_checkout_query.answer(ok=True)
    else: await pre_checkout_query.answer(ok=False, error_message="Товар недоступен")

@router.message(F.successful_payment)
async def successful_payment_handler(message: Message):
    payload = message.successful_payment.invoice_payload
    user_id = message.from_user.id
    if payload == "roulette":
        if random.random() < 0.30:
            await update_balance(user_id, 2)
            await message.answer("🎉 Поздравляем! Вы выиграли 2 запроса!")
        else: await message.answer("😢 Не повезло!")
    elif payload in BUY_PACKAGES:
        amount = BUY_PACKAGES[payload]
        await update_balance(user_id, amount)
        await message.answer(f"✅ Вы успешно купили {amount} запросов!")

async def main():
    await init_db()
    logging.info("Bot started")
    await dp.start_polling(bot)

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(name)s | %(message)s")
    try: asyncio.run(main())
    except (KeyboardInterrupt, SystemExit): logging.info("Bot stopped").
# update