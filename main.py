import asyncio
import logging
import os
import signal
import sys
from datetime import datetime, time, timedelta
from collections import defaultdict, deque
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command
from aiogram.types import (Message, ReplyKeyboardMarkup, KeyboardButton,
                           InlineKeyboardMarkup, InlineKeyboardButton, CallbackQuery)
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram import BaseMiddleware
from aiogram.types import TelegramObject
from aiogram.exceptions import TelegramNetworkError, TelegramAPIError
from database_sqlite import (
    db_manager, init_database, get_tables, check_table_availability,
    create_reservation, get_user_reservations, get_all_reservations,
    get_reservation_by_id, cancel_reservation, get_statistics,
    add_spam_log, add_to_blacklist, remove_from_blacklist,
    is_in_blacklist, get_blacklist, get_spam_statistics,
    get_available_tables
)

# --- НАСТРОЙКИ ---
BOT_TOKEN = os.getenv("BOT_TOKEN", "8681468614:AAFpAKhspNydwv6P_icgH7c1dIwdBBObhDo")
ADMIN_ID = int(os.getenv("ADMIN_ID", "1167825979"))
RESTAURANT_PHONE = os.getenv("RESTAURANT_PHONE", "+375(00) 000 00-00")

# --- НАСТРОЙКИ ЗАЩИТЫ ОТ СПАМА ---
RATE_LIMIT_MESSAGES = 10  # Максимум сообщений в минуту
RATE_LIMIT_WINDOW = 60  # Окно времени в секундах
SPAM_BAN_TIMES = [300, 1800, -1]  # Время блокировок: 5мин, 30мин, навсегда (-1)
SPAM_WARNINGS = 2  # Количество предупреждений перед блокировкой


# --- КЛАСС ЗАЩИТЫ ОТ СПАМА ---
class AntiSpam:
    def __init__(self):
        self.user_messages = defaultdict(lambda: deque())  # Время сообщений пользователя
        self.user_warnings = defaultdict(int)  # Количество предупреждений
        self.banned_users = defaultdict(float)  # Время разблокировки пользователя
        self.spam_attempts = defaultdict(int)  # Счетчик попыток спама
        self.ban_levels = defaultdict(int)  # Уровень блокировки пользователя
        self.blacklist = set()  # Черный список (постоянная блокировка)
        self.load_blacklist_from_db()

    def load_blacklist_from_db(self):
        try:
            db_blacklist = get_blacklist()
            self.blacklist = set(db_blacklist)
            logging.info(f"Загружено {len(self.blacklist)} пользователей из черного списка")
        except Exception as e:
            logging.error(f"Ошибка загрузки черного списка: {e}")

    def is_banned(self, user_id: int) -> bool:
        if user_id == ADMIN_ID:
            return False

        if user_id in self.blacklist:
            return True
        
        unban_time = self.banned_users[user_id]
        if unban_time > datetime.now().timestamp():
            return True
        elif unban_time == -1:  # Постоянная блокировка
            return True
        else:
            if user_id in self.banned_users:
                del self.banned_users[user_id]
            return False

    def add_message(self, user_id: int) -> tuple[bool, str]:
        #Добавляет сообщение и проверяет на спам
        if user_id == ADMIN_ID:
            return True, ""
        
        current_time = datetime.now().timestamp()

        if self.is_banned(user_id):
            if user_id in self.blacklist:
                return False, "🚫 Вы в черном списке. Блокировка навсегда."
            
            unban_time = self.banned_users[user_id]
            if unban_time == -1:
                return False, "🚫 Вы заблокированы навсегда."
            else:
                remaining = int(unban_time - current_time)
                return False, f"🚫 Вы заблокированы за спам на {remaining} секунд"

        self.user_messages[user_id].append(current_time)
        
        # Удаляем старые сообщения за пределами окна
        while (self.user_messages[user_id] and 
               current_time - self.user_messages[user_id][0] > RATE_LIMIT_WINDOW):
            self.user_messages[user_id].popleft()

        message_count = len(self.user_messages[user_id])
        
        if message_count > RATE_LIMIT_MESSAGES:
            self.spam_attempts[user_id] += 1
            self.user_warnings[user_id] += 1
            
            logging.warning(f"Спам-активность от пользователя {user_id}: {message_count} сообщений за {RATE_LIMIT_WINDOW}с")
            
            if self.user_warnings[user_id] >= SPAM_WARNINGS:
                # Определяем уровень блокировки
                ban_level = self.ban_levels[user_id]
                if ban_level >= len(SPAM_BAN_TIMES):
                    ban_level = len(SPAM_BAN_TIMES) - 1
                
                ban_time = SPAM_BAN_TIMES[ban_level]
                self.ban_levels[user_id] += 1
                
                # Логируем в базу данных
                if ban_time == -1:
                    self.blacklist.add(user_id)
                    self.banned_users[user_id] = -1
                    add_to_blacklist(user_id, ban_level + 1, "Превышение лимита сообщений")
                    add_spam_log(user_id, "permanent_ban", ban_level + 1, None, "Превышение лимита сообщений")
                    ban_text = "навсегда"
                    admin_ban_text = "навсегда (черный список)"
                else:
                    ban_until = current_time + ban_time
                    self.banned_users[user_id] = ban_until
                    add_spam_log(user_id, "temporary_ban", ban_level + 1, ban_time, "Превышение лимита сообщений")
                    ban_text = f"{ban_time//60} минут"
                    admin_ban_text = f"{ban_time//60} минут"

                try:
                    asyncio.create_task(
                        bot.send_message(
                            ADMIN_ID, 
                            f"⚠️ **Спам-защита**\n"
                            f"Пользователь `{user_id}` заблокирован {admin_ban_text}\n"
                            f"Уровень блокировки: {ban_level + 1}\n"
                            f"Попыток спама: {self.spam_attempts[user_id]}",
                            parse_mode="Markdown"
                        )
                    )
                except:
                    pass
                
                return False, f"🚫 Вы заблокированы за спам {ban_text}"
            else:
                remaining_warnings = SPAM_WARNINGS - self.user_warnings[user_id]
                add_spam_log(user_id, "warning", 0, None, f"Предупреждение {self.user_warnings[user_id]}/{SPAM_WARNINGS}")
                return False, f"⚠️ Слишком много сообщений! Осталось предупреждений: {remaining_warnings}"
        
        return True, ""

    def clear_user_data(self, user_id: int):
    #Очищает данные пользователя
        if user_id in self.user_messages:
            del self.user_messages[user_id]
        if user_id in self.user_warnings:
            del self.user_warnings[user_id]

    def unblock_user(self, user_id: int) -> bool:
        if user_id in self.blacklist:
            self.blacklist.remove(user_id)
            remove_from_blacklist(user_id)
        if user_id in self.banned_users:
            del self.banned_users[user_id]
        if user_id in self.ban_levels:
            del self.ban_levels[user_id]
        self.clear_user_data(user_id)
        return True

# Создаем экземпляр анти-спама
anti_spam = AntiSpam()


# --- MIDDLEWARE ДЛЯ ЗАЩИТЫ ОТ СПАМА ---
class AntiSpamMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler: callable,
        event: TelegramObject,
        data: dict
    ) -> any:
        # Проверяем только сообщения от пользователей
        if isinstance(event, Message) and event.from_user:
            user_id = event.from_user.id
            
            # Проверяем на спам
            is_allowed, message = anti_spam.add_message(user_id)
            
            if not is_allowed:
                # Если это спам, отправляем предупреждение и не передаем дальше
                await event.answer(message)
                return
        
        # Если все в порядке, передаем управление дальше
        return await handler(event, data)


# --- СОСТОЯНИЯ ---
class BookingState(StatesGroup):
    guests = State()
    date = State()
    start_time = State()
    end_time = State()
    pet = State()
    name = State()
    phone = State()


class AdminState(StatesGroup):
    wait_id = State()
    wait_unblock_id = State()
    manage_blacklist = State()


# --- ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ ---
def parse_time(time_str):
    try:
        return datetime.strptime(time_str, "%H:%M").time()
    except:
        return None


def check_table_availability_with_db(guests, date, start_time_str):
    return check_table_availability(guests, date, start_time_str)


# --- КЛАВИАТУРЫ ---
main_kb = ReplyKeyboardMarkup(
    keyboard=[[KeyboardButton(text="Забронировать столик")], [KeyboardButton(text="Мои брони")]],
    resize_keyboard=True
)

admin_kb = ReplyKeyboardMarkup(
    keyboard=[[KeyboardButton(text="📊 Статистика"), KeyboardButton(text="📋 Список всех")],
              [KeyboardButton(text="🔍 Найти по ID"), KeyboardButton(text="🛡️ Спам-статистика")],
              [KeyboardButton(text="⛔ Черный список"), KeyboardButton(text="🔓 Разблокировать")],
              [KeyboardButton(text="Выход из админки")]], resize_keyboard=True
)


def get_guests_kb():
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="1"), KeyboardButton(text="2")],
                  [KeyboardButton(text="3"), KeyboardButton(text="4")],
                  [KeyboardButton(text="Отмена")]], resize_keyboard=True
    )


def get_dates_kb():
    buttons = []
    now = datetime.now()
    start = 1 if now.hour >= 22 else 0
    for i in range(start, start + 7):
        d_obj = now + timedelta(days=i)
        d_str = d_obj.strftime("%d.%m")
        label = "Сегодня" if i == 0 else "Завтра" if i == 1 else ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"][d_obj.weekday()]
        buttons.append([KeyboardButton(text=f"{label} ({d_str})")])
    buttons.append([KeyboardButton(text="Отмена")])
    return ReplyKeyboardMarkup(keyboard=buttons, resize_keyboard=True)


def get_start_time_kb(guests, chosen_date):
    buttons = []
    now = datetime.now()
    start_h = max(8, now.hour + 1) if chosen_date == now.strftime("%d.%m") else 8
    row = []
    for h in range(start_h, 23):
        t_str = f"{h:02d}:00"
        if check_table_availability_with_db(guests, chosen_date, t_str):
            row.append(KeyboardButton(text=t_str))
        if len(row) == 4: buttons.append(row); row = []
    if row: buttons.append(row)
    buttons.append([KeyboardButton(text="❌ Нет подходящего времени"), KeyboardButton(text="Отмена")])
    return ReplyKeyboardMarkup(keyboard=buttons, resize_keyboard=True)


def get_end_time_kb(start_time_str):
    buttons = []
    s_h = int(start_time_str.split(':')[0])
    row = []
    for h in range(s_h + 1, 24):
        row.append(KeyboardButton(text=f"{h:02d}:00"))
        if len(row) == 4: buttons.append(row); row = []
    if row: buttons.append(row)
    buttons.append([KeyboardButton(text="Отмена")])
    return ReplyKeyboardMarkup(keyboard=buttons, resize_keyboard=True)


pet_kb = ReplyKeyboardMarkup(
    keyboard=[[KeyboardButton(text="С питомцем 🐕🐈"), KeyboardButton(text="Без питомца 🚫")],
              [KeyboardButton(text="Отмена")]], resize_keyboard=True
)

phone_kb = ReplyKeyboardMarkup(
    keyboard=[[KeyboardButton(text="📱 Поделиться номером", request_contact=True)],
              [KeyboardButton(text="Отмена")]], resize_keyboard=True
)

# --- ИНИЦИАЛИЗАЦИЯ БОТА ---
bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

# Добавляем middleware для защиты от спама
dp.message.middleware(AntiSpamMiddleware())


# --- АДМИН-ХЭНДЛЕРЫ ---
@dp.message(Command("admin"), F.from_user.id == ADMIN_ID)
async def admin_main(message: Message):
    await message.answer("Панель администратора:", reply_markup=admin_kb)


@dp.message(F.text == "Выход из админки")
async def admin_out(message: Message):
    await message.answer("Возврат в меню...", reply_markup=main_kb)


@dp.message(F.text == "📊 Статистика", F.from_user.id == ADMIN_ID)
async def admin_stats(message: Message):
    stats = get_statistics()
    await message.answer(f"Всего броней в базе: <b>{stats['total_reservations']}</b>\n"
                      f"Активных броней: <b>{stats['active_reservations']}</b>", parse_mode="HTML")


@dp.message(F.text == "📋 Список всех", F.from_user.id == ADMIN_ID)
async def admin_list(message: Message):
    reservations = get_all_reservations(15)
    if not reservations: return await message.answer("Броней пока нет.")
    txt = "<b>Последние брони:</b>\n"
    for r in reservations:
        txt += f"ID: <code>{r['res_id']}</code> | {r['date']} | {r['name']}\n"
    await message.answer(txt, parse_mode="HTML")


@dp.message(F.text == "🔍 Найти по ID", F.from_user.id == ADMIN_ID)
async def find_ask(message: Message, state: FSMContext):
    await message.answer("Пришлите ID брони:")
    await state.set_state(AdminState.wait_id)


@dp.message(AdminState.wait_id, F.from_user.id == ADMIN_ID)
async def find_res(message: Message, state: FSMContext):
    try:
        res_id = int(message.text)
        res = get_reservation_by_id(res_id)
        if res:
            txt = (f"🆔 <b>Бронь №{res['res_id']}</b>\n👤 Имя: {res['name']}\n📞 Тел: {res['phone']}\n"
                   f"📅 Дата: {res['date']} ({res['start_time']}-{res['end_time']})\n"
                   f"👥 Гостей: {res['guests']} | 🐾 {res['pet']}\n🍽 Стол: №{res['table_id']}")
            await message.answer(txt, parse_mode="HTML")
        else:
            await message.answer("ID не найден.")
    except ValueError:
        await message.answer("Неверный формат ID. Введите число.")
    await state.clear()


@dp.message(F.text == "🛡️ Спам-статистика", F.from_user.id == ADMIN_ID)
async def spam_stats(message: Message):
    current_time = datetime.now().timestamp()
    temp_banned_count = sum(1 for unban_time in anti_spam.banned_users.values() 
                           if unban_time > current_time and unban_time != -1)
    perm_banned_count = len(anti_spam.blacklist)
    warnings_count = len(anti_spam.user_warnings)
    spam_attempts = sum(anti_spam.spam_attempts.values())
    

    db_stats = get_spam_statistics()
    
    txt = (f"🛡️ <b>Статистика спам-защиты</b>\n\n"
           f"🚫 Временных блокировок: {temp_banned_count}\n"
           f"⛔ В черном списке: {perm_banned_count}\n"
           f"⚠️ Предупреждений выдано: {warnings_count}\n"
           f"🔢 Попыток спама всего: {spam_attempts}\n"
           f"📊 Лимит сообщений: {RATE_LIMIT_MESSAGES} в {RATE_LIMIT_WINDOW}с\n"
           f"⏰ Уровни блокировок: 5мин → 30мин → навсегда\n\n"
           f"📈 <b>За последние 30 дней:</b>\n"
           f"Временных блокировок: {db_stats['temporary_bans']}\n"
           f"Постоянных блокировок: {db_stats['permanent_bans']}\n"
           f"Предупреждений: {db_stats['warnings']}")
    

    temp_blocked = []
    for user_id, unban_time in anti_spam.banned_users.items():
        if unban_time > current_time and unban_time != -1:
            remaining = int(unban_time - current_time)
            level = anti_spam.ban_levels.get(user_id, 1)
            temp_blocked.append(f"• ID: <code>{user_id}</code> - {remaining}с (уровень {level})")
    

    if anti_spam.blacklist:
        txt += f"\n\n⛔ <b>Черный список:</b>\n"
        for user_id in anti_spam.blacklist:
            txt += f"• ID: <code>{user_id}</code> (навсегда)\n"
    
    if temp_blocked:
        txt += f"\n\n🚫 <b>Временные блокировки:</b>\n"
        txt += "\n".join(temp_blocked)
    
    await message.answer(txt, parse_mode="HTML")


@dp.message(F.text == "🔓 Разблокировать", F.from_user.id == ADMIN_ID)
async def unblock_ask(message: Message, state: FSMContext):
    await message.answer("Пришлите ID пользователя для разблокировки:")
    await state.set_state(AdminState.wait_unblock_id)


@dp.message(AdminState.wait_unblock_id, F.from_user.id == ADMIN_ID)
async def unblock_user(message: Message, state: FSMContext):
    try:
        user_id = int(message.text)
        if anti_spam.unblock_user(user_id):
            await message.answer(f"✅ Пользователь {user_id} полностью разблокирован")
        else:
            await message.answer(f"❌ Пользователь {user_id} не найден в заблокированных")
    except ValueError:
        await message.answer("❌ Неверный формат ID. Введите число.")
    await state.clear()


@dp.message(F.text == "⛔ Черный список", F.from_user.id == ADMIN_ID)
async def show_blacklist(message: Message, state: FSMContext):
    if not anti_spam.blacklist:
        return await message.answer("⛔ Черный список пуст")
    
    txt = "⛔ <b>ЧЕРНЫЙ СПИСОК ПОЛЬЗОВАТЕЛЕЙ</b>\n\n"
    
    for i, user_id in enumerate(anti_spam.blacklist, 1):
        try:
            user_info = await bot.get_chat(user_id)
            username = f"@{user_info.username}" if user_info.username else "нет username"
            name = user_info.full_name or "нет имени"
            txt += f"{i}. <b>TG ID:</b> <code>{user_id}</code>\n"
            txt += f"   <b>Имя:</b> {name}\n"
            txt += f"   <b>Username:</b> {username}\n\n"
        except Exception:
            txt += f"{i}. <b>TG ID:</b> <code>{user_id}</code>\n"
            txt += f"   <b>Имя:</b> недоступно\n"
            txt += f"   <b>Username:</b> недоступно\n\n"
    
    txt += "💡 Для удаления из черного списка используйте кнопку '🔓 Разблокировать'"
    
    await message.answer(txt, parse_mode="HTML")


# --- КЛИЕНТСКИЕ ХЭНДЛЕРЫ ---
@dp.message(Command("start"))
async def start(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("Привет! Я помогу забронировать столик.", reply_markup=main_kb)


@dp.message(F.text == "Забронировать столик")
async def book_1(message: Message, state: FSMContext):
    await message.answer("Сколько будет гостей?", reply_markup=get_guests_kb())
    await state.set_state(BookingState.guests)


@dp.message(BookingState.guests)
async def book_2(message: Message, state: FSMContext):
    if message.text == "Отмена": await state.clear(); return await message.answer("Отменено", reply_markup=main_kb)
    if not message.text.isdigit(): return await message.answer("Выберите число.")
    await state.update_data(guests=int(message.text))
    await message.answer("Выберите дату:", reply_markup=get_dates_kb())
    await state.set_state(BookingState.date)


@dp.message(BookingState.date)
async def book_3(message: Message, state: FSMContext):
    if message.text == "Отмена": await state.clear(); return await message.answer("Отменено", reply_markup=main_kb)
    d = message.text.split("(")[1].replace(")", "") if "(" in message.text else message.text
    u = await state.get_data()
    await state.update_data(date=d)
    await message.answer("Выберите время начала:", reply_markup=get_start_time_kb(u['guests'], d))
    await state.set_state(BookingState.start_time)


@dp.message(BookingState.start_time)
async def book_4(message: Message, state: FSMContext):
    if message.text == "Отмена": await state.clear(); return await message.answer("Отменено", reply_markup=main_kb)
    if message.text == "❌ Нет подходящего времени":
        return await message.answer(f"Позвоните нам: {RESTAURANT_PHONE} или выберите другой день.",
                                    reply_markup=get_dates_kb())
    await state.update_data(start_time=message.text, parsed_start=parse_time(message.text))
    await message.answer("До скольки планируете быть?", reply_markup=get_end_time_kb(message.text))
    await state.set_state(BookingState.end_time)


@dp.message(BookingState.end_time)
async def book_5(message: Message, state: FSMContext):
    if message.text == "Отмена": await state.clear(); return await message.answer("Отменено", reply_markup=main_kb)
    u = await state.get_data()
    if not parse_time(message.text) or parse_time(message.text) <= u['parsed_start']:
        return await message.answer("Выберите время позже начала.")
    await state.update_data(end_time=message.text, parsed_end=parse_time(message.text))
    await message.answer("Будете с питомцем?", reply_markup=pet_kb)
    await state.set_state(BookingState.pet)


@dp.message(BookingState.pet)
async def book_6(message: Message, state: FSMContext):
    if message.text == "Отмена": await state.clear(); return await message.answer("Отменено", reply_markup=main_kb)
    await state.update_data(pet=message.text)
    u = await state.get_data()

    available_tables = get_available_tables(u['guests'], u['date'], u['start_time'])
    
    if available_tables:
        table_id = available_tables[0]['id']
        await state.update_data(table_id=table_id)
        await message.answer("Напишите ваше имя:",
                             reply_markup=ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="Отмена")]],
                                                              resize_keyboard=True))
        await state.set_state(BookingState.name)
    else:
        retry_kb = ReplyKeyboardMarkup(
            keyboard=[
                [KeyboardButton(text="🔄 Выбрать другое время")],
                [KeyboardButton(text="📅 Выбрать другую дату")],
                [KeyboardButton(text="Отмена")]
            ],
            resize_keyboard=True
        )
        await message.answer("К сожалению, на это время нет свободных столов. Выберите:", reply_markup=retry_kb)


@dp.message(BookingState.name)
async def book_7(message: Message, state: FSMContext):
    if message.text == "Отмена": await state.clear(); return await message.answer("Отменено", reply_markup=main_kb)
    if message.text == "🔄 Выбрать другое время":
        u = await state.get_data()
        await message.answer("Выберите другое время начала:", reply_markup=get_start_time_kb(u['guests'], u['date']))
        await state.set_state(BookingState.start_time)
        return
    if message.text == "📅 Выбрать другую дату":
        u = await state.get_data()
        await message.answer("Выберите другую дату:", reply_markup=get_dates_kb())
        await state.set_state(BookingState.date)
        return
    await state.update_data(name=message.text)
    await message.answer("Поделитесь номером телефона:", reply_markup=phone_kb)
    await state.set_state(BookingState.phone)


@dp.message(BookingState.phone)
async def book_final(message: Message, state: FSMContext):
    if message.text == "Отмена": await state.clear(); return await message.answer("Отменено", reply_markup=main_kb)
    ph = message.contact.phone_number if message.contact else message.text
    u = await state.get_data()
    rid = int(datetime.now().timestamp() * 100) % 1000000

    reservation_data = {
        'reservation_id': rid,
        'user_id': message.from_user.id,
        'name': u['name'],
        'phone': ph,
        'guests': u['guests'],
        'date': u['date'],
        'start_time': u['start_time'],
        'end_time': u['end_time'],
        'pet': u['pet']
    }
    
    success, table_id = create_reservation(reservation_data)
    
    if success:
        anti_spam.clear_user_data(message.from_user.id)

        await message.answer(f"✅ Бронь №{rid} создана! Ждем вас.", reply_markup=main_kb)

        # Админу с улучшенной обработкой ошибок
        safe_n = u['name'].replace("<", "").replace(">", "")
        admin_m = (f"🔔 <b>НОВАЯ БРОНЬ №{rid}</b>\n👤 {safe_n}\n📞 <code>{ph}</code>\n"
                   f"📅 {u['date']} ({u['start_time']}-{u['end_time']})\n👥 {u['guests']} чел. | {u['pet']}\n🍽 Стол №{table_id}")
        

        for attempt in range(3):
            try:
                await bot.send_message(ADMIN_ID, admin_m, parse_mode="HTML")
                break  # Успешно отправлено
            except Exception as e:
                logging.error(f"Ошибка отправки уведомления админу (попытка {attempt + 1}): {e}")
                if attempt == 2:  # Последняя попытка
                    logging.critical(f"Не удалось отправить уведомление о брони №{rid} админу {ADMIN_ID}")
                await asyncio.sleep(1)  # Небольшая задержка между попытками
    else:
        await message.answer("❌ Ошибка при создании бронирования. Попробуйте еще раз.", reply_markup=main_kb)
    
    await state.clear()


@dp.message(F.text == "Мои брони")
async def my_res(message: Message):
    my = get_user_reservations(message.from_user.id)
    if not my: return await message.answer("У вас нет броней.")
    for r in my:
        txt = f"📍 <b>Бронь №{r['res_id']}</b>\n📅 {r['date']} | ⏰ {r['start_time']}-{r['end_time']}\n🍽 Стол №{r['table_id']}"
        kb = InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="❌ Отменить", callback_data=f"del_{r['res_id']}")]])
        await message.answer(txt, reply_markup=kb, parse_mode="HTML")


@dp.callback_query(F.data.startswith("del_"))
async def del_res(call: CallbackQuery):
    rid = int(call.data.split("_")[1])
    success = cancel_reservation(rid)
    
    if success:
        await call.message.edit_text(f"🚫 Бронь №{rid} отменена.")
        
        # Улучшенное уведомление админа об отмене
        cancel_msg = f"⚠️ Клиент отменил бронь №{rid}"
        for attempt in range(3):
            try:
                await bot.send_message(ADMIN_ID, cancel_msg)
                break
            except Exception as e:
                logging.error(f"Ошибка отправки уведомления об отмене (попытка {attempt + 1}): {e}")
                if attempt == 2:
                    logging.critical(f"Не удалось отправить уведомление об отмене брони №{rid}")
                await asyncio.sleep(1)
    else:
        await call.message.edit_text(f"❌ Не удалось отменить бронь №{rid}")


@dp.message()
async def unknown(message: Message):
    if message.sticker: await message.answer_sticker(
        "CAACAgIAAxkBAANWafzrqNZUu2bwzjZrXHQBmhNxyhIAAsgWAAJnTOlLBsF5EwijKFg7BA")
    await message.answer("Используйте меню:", reply_markup=main_kb)


async def safe_start_bot():
    """Безопасный запуск бота с обработкой ошибок"""
    max_retries = 5
    retry_count = 0
    
    while retry_count < max_retries:
        try:
            logging.info(f"Попытка запуска бота #{retry_count + 1}")
            
            # Инициализируем базу данных
            if not init_database():
                logging.error("Не удалось инициализировать базу данных")
                return
            
            # Пробуем удалить webhook с таймаутом
            try:
                await asyncio.wait_for(bot.delete_webhook(drop_pending_updates=True), timeout=30)
            except asyncio.TimeoutError:
                logging.warning("Таймаут при удалении webhook, продолжаем запуск")
            except Exception as e:
                logging.error(f"Ошибка при удалении webhook: {e}")
                # Продолжаем запуск даже если не удалось удалить webhook
            
            # Запускаем polling
            await dp.start_polling(bot)
            
        except TelegramNetworkError as e:
            logging.error(f"Сетевая ошибка Telegram: {e}")
            retry_count += 1
            if retry_count < max_retries:
                wait_time = min(60 * retry_count, 300)  # Увеличиваем время ожидания
                logging.info(f"Перезапуск через {wait_time} секунд...")
                await asyncio.sleep(wait_time)
            else:
                logging.critical("Превышено максимальное количество попыток подключения")
                sys.exit(1)
                
        except TelegramAPIError as e:
            logging.error(f"Ошибка API Telegram: {e}")
            retry_count += 1
            if retry_count < max_retries:
                wait_time = 30 * retry_count
                logging.info(f"Перезапуск через {wait_time} секунд...")
                await asyncio.sleep(wait_time)
            else:
                logging.critical("Превышено максимальное количество попыток")
                sys.exit(1)
                
        except Exception as e:
            logging.error(f"Неожиданная ошибка: {e}")
            retry_count += 1
            if retry_count < max_retries:
                wait_time = 30
                logging.info(f"Перезапуск через {wait_time} секунд...")
                await asyncio.sleep(wait_time)
            else:
                logging.critical("Превышено максимальное количество попыток")
                sys.exit(1)


def signal_handler(signum, frame):
    logging.info(f"Получен сигнал {signum}, завершаем работу...")
    if db_manager.connection:
        db_manager.disconnect()
    sys.exit(0)


async def main():
    # Настройка логирования
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
        handlers=[
            logging.FileHandler('bot.log'),
            logging.StreamHandler()
        ]
    )
    
    # Устанавливаем обработчики сигналов
    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)
    
    logging.info("Запуск бота с защитой от спама и MS SQL базой данных...")
    await safe_start_bot()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logging.info("Бот остановлен пользователем")
    except Exception as e:
        logging.critical(f"Критическая ошибка при запуске: {e}")
    finally:
        if db_manager.connection:
            db_manager.disconnect()
