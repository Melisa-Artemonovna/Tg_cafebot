import sqlite3
import logging
import json
import os
from datetime import datetime, date, time
from typing import List, Dict, Optional, Tuple

# --- НАСТРОЙКИ ПОДКЛЮЧЕНИЯ К SQLITE ---
# Путь к БД для Amvera
if os.path.exists("/data"):
    DB_PATH = "/data/cafe.db"
else:
    DB_PATH = "cafe.db"

class DatabaseManager:
    def __init__(self):
        self.connection = None
        self.connect()
    
    def connect(self):
        try:
            self.connection = sqlite3.connect(DB_PATH, check_same_thread=False)
            self.connection.row_factory = sqlite3.Row
            self.init_database()
            logging.info(f"Подключение к SQLite успешно установлено: {DB_PATH}")
            return True
        except Exception as e:
            logging.error(f"Ошибка подключения к базе данных: {e}")
            return False
    
    def disconnect(self):
        if self.connection:
            self.connection.close()
            logging.info("Соединение с базой данных закрыто")
    
    def execute_query(self, query: str, params: tuple = None) -> List[Dict]:
        #Выполняет SELECT запрос и возвращает результат
        try:
            cursor = self.connection.cursor()
            if params:
                cursor.execute(query, params)
            else:
                cursor.execute(query)
            
            result = [dict(row) for row in cursor.fetchall()]
            cursor.close()
            return result
        except Exception as e:
            logging.error(f"Ошибка выполнения запроса: {e}")
            return []
    
    def execute_non_query(self, query: str, params: tuple = None) -> bool:
        #Выполняет INSERT, UPDATE, DELETE запросы
        try:
            cursor = self.connection.cursor()
            if params:
                cursor.execute(query, params)
            else:
                cursor.execute(query)
            
            self.connection.commit()
            cursor.close()
            return True
        except Exception as e:
            logging.error(f"Ошибка выполнения запроса: {e}")
            return False
    
    def init_database(self):
        #Инициализирует базу данных при первом запуске
        cursor = self.connection.cursor()
        
        # Создаем таблицу столов
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS tables (
            id INTEGER PRIMARY KEY,
            capacity INTEGER NOT NULL
        )
        """)
        
        # Создаем таблицу бронирований
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS reservations (
            reservation_id INTEGER PRIMARY KEY,
            user_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            phone TEXT NOT NULL,
            table_id INTEGER NOT NULL,
            reservation_date TEXT NOT NULL,
            start_time TEXT NOT NULL,
            end_time TEXT NOT NULL,
            guests_count INTEGER NOT NULL,
            has_pet INTEGER DEFAULT 0,
            status TEXT DEFAULT 'active',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """)
        
        # Создаем таблицу логов спам-защиты
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS spam_logs (
            log_id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            action_type TEXT NOT NULL,
            ban_level INTEGER DEFAULT 0,
            ban_duration_seconds INTEGER,
            reason TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """)
        
        # Создаем таблицу черного списка
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS blacklist (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL UNIQUE,
            ban_level INTEGER DEFAULT 1,
            reason TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
        """)
        
        # Проверяем, есть ли столы
        cursor.execute("SELECT COUNT(*) FROM tables")
        if cursor.fetchone()[0] == 0:
            # Добавляем столы
            for i in range(1, 9):  # Столы 1-8 на 2 человека
                cursor.execute("INSERT INTO tables (id, capacity) VALUES (?, ?)", (i, 2))
            for i in range(9, 14):  # Столы 9-13 на 4 человека
                cursor.execute("INSERT INTO tables (id, capacity) VALUES (?, ?)", (i, 4))
            logging.info("Добавлены начальные столы в базу данных")
        
        self.connection.commit()
        cursor.close()

# --- ФУНКЦИИ РАБОТЫ С БАЗОЙ ДАННЫХ ---

db_manager = DatabaseManager()

def init_database():
    """Инициализация базы данных и очистка старых данных"""
    try:
        # Очищаем старые бронирования
        cursor = db_manager.connection.cursor()
        cursor.execute("""
        UPDATE reservations 
        SET status = 'completed' 
        WHERE reservation_date < date('now')
        AND status = 'active'
        """)
        db_manager.connection.commit()
        cursor.close()
        logging.info("Старые бронирования успешно очищены")
        return True
    except Exception as e:
        logging.error(f"Ошибка инициализации базы данных: {e}")
        return False

def get_tables() -> List[Dict]:
    """Получает список всех столов"""
    query = "SELECT id, capacity FROM tables ORDER BY id"
    return db_manager.execute_query(query)

def check_table_availability(guests: int, reservation_date: str, start_time: str) -> bool:
    """Проверяет доступность столов для указанных параметров"""
    query = """
    SELECT COUNT(*) as count
    FROM tables t
    WHERE t.capacity >= ?
    AND NOT EXISTS (
        SELECT 1 
        FROM reservations r 
        WHERE r.table_id = t.id 
        AND r.reservation_date = ?
        AND r.status = 'active'
        AND (r.start_time < ? AND time(r.start_time, '+1 hour') > ?)
    )
    """
    
    result = db_manager.execute_query(query, (guests, reservation_date, start_time, start_time))
    return result[0]['count'] > 0 if result else False

def get_available_tables(guests: int, reservation_date: str, start_time: str) -> List[Dict]:
    """Получает список доступных столов"""
    query = """
    SELECT DISTINCT t.id, t.capacity
    FROM tables t
    WHERE t.capacity >= ?
    AND NOT EXISTS (
        SELECT 1 
        FROM reservations r 
        WHERE r.table_id = t.id 
        AND r.reservation_date = ?
        AND r.status = 'active'
        AND (r.start_time < ? AND time(r.start_time, '+1 hour') > ?)
    )
    ORDER BY t.capacity, t.id
    """
    
    return db_manager.execute_query(query, (guests, reservation_date, start_time, start_time))

def create_reservation(reservation_data: Dict) -> Tuple[bool, int]:
    """Создает новое бронирование"""
    try:
        # Находим подходящий стол
        available_tables = get_available_tables(
            reservation_data['guests'],
            reservation_data['date'],
            reservation_data['start_time']
        )
        
        if not available_tables:
            return False, 0
        
        table_id = available_tables[0]['id']
        
        # Вставляем бронирование
        query = """
        INSERT INTO reservations (
            reservation_id, user_id, name, phone, table_id,
            reservation_date, start_time, end_time, guests_count, has_pet
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """
        
        params = (
            reservation_data['reservation_id'],
            reservation_data['user_id'],
            reservation_data['name'],
            reservation_data['phone'],
            table_id,
            reservation_data['date'],
            reservation_data['start_time'],
            reservation_data['end_time'],
            reservation_data['guests'],
            1 if reservation_data.get('pet') and 'питомцем' in reservation_data['pet'] else 0
        )
        
        success = db_manager.execute_non_query(query, params)
        return success, table_id
    except Exception as e:
        logging.error(f"Ошибка создания бронирования: {e}")
        return False, 0

def get_user_reservations(user_id: int) -> List[Dict]:
    """Получает бронирования пользователя"""
    query = """
    SELECT reservation_id as res_id, user_id, name, phone, table_id,
           reservation_date as date, start_time, end_time, guests_count as guests,
           CASE WHEN has_pet = 1 THEN 'С питомцем 🐕🐈' ELSE 'Без питомца 🚫' END as pet
    FROM reservations
    WHERE user_id = ? AND status = 'active'
    ORDER BY reservation_date, start_time
    """
    
    return db_manager.execute_query(query, (user_id,))

def get_all_reservations(limit: int = 15) -> List[Dict]:
    """Получает все бронирования с ограничением"""
    query = """
    SELECT reservation_id as res_id, user_id, name, 
           reservation_date as date
    FROM reservations
    WHERE status = 'active'
    ORDER BY created_at DESC
    LIMIT ?
    """
    
    return db_manager.execute_query(query, (limit,))

def get_reservation_by_id(reservation_id: int) -> Optional[Dict]:
    """Находит бронирование по ID"""
    query = """
    SELECT reservation_id as res_id, user_id, name, phone, table_id,
           reservation_date as date, start_time, end_time, guests_count as guests,
           CASE WHEN has_pet = 1 THEN 'С питомцем 🐕🐈' ELSE 'Без питомца 🚫' END as pet
    FROM reservations
    WHERE reservation_id = ? AND status = 'active'
    """
    
    result = db_manager.execute_query(query, (reservation_id,))
    return result[0] if result else None

def cancel_reservation(reservation_id: int) -> bool:
    """Отменяет бронирование"""
    query = "UPDATE reservations SET status = 'cancelled' WHERE reservation_id = ?"
    return db_manager.execute_non_query(query, (reservation_id,))

def get_statistics() -> Dict:
    """Получает статистику по бронированиям"""
    query = """
    SELECT 
        COUNT(*) as total_reservations,
        COUNT(CASE WHEN reservation_date >= date('now') THEN 1 END) as active_reservations
    FROM reservations
    WHERE status = 'active'
    """
    
    result = db_manager.execute_query(query)
    return result[0] if result else {"total_reservations": 0, "active_reservations": 0}

# --- ФУНКЦИИ ДЛЯ РАБОТЫ СО СПАМ-ЗАЩИТОЙ ---

def add_spam_log(user_id: int, action_type: str, ban_level: int = 0, 
                ban_duration: int = None, reason: str = None) -> bool:
    """Добавляет запись в лог спам-защиты"""
    query = """
    INSERT INTO spam_logs (user_id, action_type, ban_level, ban_duration_seconds, reason)
    VALUES (?, ?, ?, ?, ?)
    """
    
    return db_manager.execute_non_query(query, (user_id, action_type, ban_level, ban_duration, reason))

def add_to_blacklist(user_id: int, ban_level: int = 1, reason: str = None) -> bool:
    """Добавляет пользователя в черный список"""
    query = "INSERT INTO blacklist (user_id, ban_level, reason) VALUES (?, ?, ?)"
    return db_manager.execute_non_query(query, (user_id, ban_level, reason))

def remove_from_blacklist(user_id: int) -> bool:
    """Удаляет пользователя из черного списка"""
    query = "DELETE FROM blacklist WHERE user_id = ?"
    return db_manager.execute_non_query(query, (user_id,))

def is_in_blacklist(user_id: int) -> bool:
    """Проверяет, находится ли пользователь в черном списке"""
    query = "SELECT COUNT(*) as count FROM blacklist WHERE user_id = ?"
    result = db_manager.execute_query(query, (user_id,))
    return result[0]['count'] > 0 if result else False

def get_blacklist() -> List[int]:
    """Получает список всех пользователей в черном списке"""
    query = "SELECT user_id FROM blacklist ORDER BY created_at"
    result = db_manager.execute_query(query)
    return [row['user_id'] for row in result]

def get_spam_statistics() -> Dict:
    """Получает статистику по спам-защите"""
    query = """
    SELECT 
        COUNT(CASE WHEN action_type = 'temporary_ban' THEN 1 END) as temporary_bans,
        COUNT(CASE WHEN action_type = 'permanent_ban' THEN 1 END) as permanent_bans,
        COUNT(CASE WHEN action_type = 'warning' THEN 1 END) as warnings,
        COUNT(*) as total_actions
    FROM spam_logs
    WHERE created_at >= datetime('now', '-30 days')
    """
    
    result = db_manager.execute_query(query)
    return result[0] if result else {"temporary_bans": 0, "permanent_bans": 0, "warnings": 0, "total_actions": 0}

def cleanup_old_spam_logs(days: int = 30) -> int:
    """Очищает старые логи спам-защиты"""
    query = "DELETE FROM spam_logs WHERE created_at < datetime('now', '-{} days')".format(days)
    try:
        cursor = db_manager.connection.cursor()
        cursor.execute(query)
        deleted_count = cursor.rowcount
        db_manager.connection.commit()
        cursor.close()
        return deleted_count
    except Exception as e:
        logging.error(f"Ошибка очистки логов спам-защиты: {e}")
        return 0
