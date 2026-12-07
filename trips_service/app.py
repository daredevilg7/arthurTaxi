import os
import uuid
import psycopg2
from psycopg2 import pool
from psycopg2.extras import RealDictCursor
from flask import Flask, jsonify, request, g
from flask_cors import CORS
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from dotenv import load_dotenv
from enum import Enum
import requests
from datetime import datetime

load_dotenv()

app = Flask(__name__)
CORS(app)


# ============================================================
# ENUM'ы статусов
# ============================================================
class TripStatus(str, Enum):
    REQUESTED = 'requested'
    DRIVER_ASSIGNED = 'driver_assigned'
    IN_PROGRESS = 'in_progress'
    COMPLETED = 'completed'
    CANCELLED = 'cancelled'


class FareStatus(str, Enum):
    NOT_REQUESTED = 'not_requested'
    PENDING = 'pending'
    CALCULATED = 'calculated'
    FAILED = 'failed'


# ============================================================
# Коды ошибок
# ============================================================
class ErrorCode(str, Enum):
    VALIDATION_ERROR = 'VALIDATION_ERROR'
    INTERNAL_ERROR = 'INTERNAL_ERROR'
    TRIP_NOT_FOUND = 'TRIP_NOT_FOUND'
    DUPLICATE_TRIP = 'DUPLICATE_TRIP'
    INVALID_TRANSITION = 'INVALID_TRANSITION'
    NO_DRIVER_ASSIGNED = 'NO_DRIVER_ASSIGNED'
    DRIVER_ALREADY_ASSIGNED = 'DRIVER_ALREADY_ASSIGNED'
    DRIVER_ASSIGNMENT_FAILED = 'DRIVER_ASSIGNMENT_FAILED'
    DRIVERS_SERVICE_UNAVAILABLE = 'DRIVERS_SERVICE_UNAVAILABLE'
    DRIVERS_SERVICE_TIMEOUT = 'DRIVERS_SERVICE_TIMEOUT'
    DRIVERS_SERVICE_ERROR = 'DRIVERS_SERVICE_ERROR'
    DRIVER_NOT_AVAILABLE = 'DRIVER_NOT_AVAILABLE'
    PRICING_SERVICE_UNAVAILABLE = 'PRICING_SERVICE_UNAVAILABLE'
    PRICING_SERVICE_TIMEOUT = 'PRICING_SERVICE_TIMEOUT'
    PRICING_SERVICE_ERROR = 'PRICING_SERVICE_ERROR'
    DRIVER_RELEASE_FAILED = 'DRIVER_RELEASE_FAILED'
    TRIP_ALREADY_COMPLETED = 'TRIP_ALREADY_COMPLETED'


# ============================================================
# Пул соединений с БД
# ============================================================
db_pool = pool.ThreadedConnectionPool(
    1, 10,
    host=os.getenv('DB_HOST', 'localhost'),
    port=os.getenv('DB_PORT', '5432'),
    database=os.getenv('DB_NAME', 'main_db'),
    user=os.getenv('DB_USER', 'admin'),
    password=os.getenv('DB_PASS', 'secret_password')
)


@app.teardown_appcontext
def close_connection(exception):
    conn = g.pop('db', None)
    if conn is not None:
        db_pool.putconn(conn)


def get_db():
    if 'db' not in g:
        g.db = db_pool.getconn()
    return g.db


# ============================================================
# Конфигурация внешних сервисов
# ============================================================
DRIVERS_SERVICE_URL = os.getenv('DRIVERS_SERVICE_URL', 'http://drivers_service:5000')
PRICING_SERVICE_URL = os.getenv('PRICING_SERVICE_URL', 'http://pricing_service:5000')
HTTP_TIMEOUT = 5


# ============================================================
# Pydantic модели
# ============================================================
class TripCreate(BaseModel):
    trip_reference: str = Field(max_length=100)
    rider_reference: str = Field(max_length=100)
    origin_zone: str = Field(max_length=50)
    destination_zone: str = Field(max_length=50)
    tariff_code: str = Field(max_length=50)


class TripPatch(BaseModel):
    model_config = ConfigDict(extra='forbid')

    rider_reference: str | None = Field(default=None, max_length=100)
    origin_zone: str | None = Field(default=None, max_length=50)
    destination_zone: str | None = Field(default=None, max_length=50)
    tariff_code: str | None = Field(default=None, max_length=50)


class TripAssign(BaseModel):
    driver_id: int = Field(ge=1, le=2147483647)


class TripComplete(BaseModel):
    actual_distance_m: int = Field(ge=0, le=2147483647)
    actual_duration_seconds: int = Field(ge=0, le=2147483647)


# ============================================================
# Инициализация БД
# ============================================================
def init_db():
    conn = db_pool.getconn()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS trips (
                    id SERIAL PRIMARY KEY,
                    trip_reference VARCHAR(100) UNIQUE NOT NULL,
                    rider_reference VARCHAR(100) NOT NULL,
                    origin_zone VARCHAR(50) NOT NULL,
                    destination_zone VARCHAR(50) NOT NULL,
                    tariff_code VARCHAR(50) NOT NULL,
                    driver_id INTEGER,
                    status VARCHAR(20) DEFAULT 'requested' NOT NULL,
                    fare_status VARCHAR(20) DEFAULT 'not_requested' NOT NULL,
                    actual_distance_m INTEGER,
                    actual_duration_seconds INTEGER,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            conn.commit()
    finally:
        db_pool.putconn(conn)


init_db()


# ============================================================
# Вспомогательные функции
# ============================================================
def error_response(code: ErrorCode, message: str, status_code: int):
    return jsonify({'error': {'code': code.value, 'message': message}}), status_code


def trip_to_dict(row):
    """Преобразует строку из БД в словарь"""
    return {
        'id': row['id'],
        'trip_reference': row['trip_reference'],
        'rider_reference': row['rider_reference'],
        'origin_zone': row['origin_zone'],
        'destination_zone': row['destination_zone'],
        'tariff_code': row['tariff_code'],
        'driver_id': row['driver_id'],
        'status': row['status'],
        'fare_status': row['fare_status'],
        'actual_distance_m': row['actual_distance_m'],
        'actual_duration_seconds': row['actual_duration_seconds'],
        'created_at': row['created_at'].isoformat() if row['created_at'] else None
    }


def get_trip_from_db(cur, trip_id, *, for_update=False):
    """Получает поездку по id"""
    lock = " FOR UPDATE" if for_update else ""
    cur.execute("""
        SELECT id, trip_reference, rider_reference, origin_zone, destination_zone,
               tariff_code, driver_id, status, fare_status, actual_distance_m,
               actual_duration_seconds, created_at
        FROM trips WHERE id = %s
    """ + lock, (trip_id,))
    return cur.fetchone()


# ============================================================
# Эндпоинты
# ============================================================

@app.route('/health')
def health():
    return jsonify({'status': 'healthy', 'service': 'trips_service'})


@app.route('/api/v1/trips', methods=['POST'])
def create_trip():
    """Создание новой поездки"""
    try:
        data = TripCreate.model_validate(request.get_json(silent=True))
    except ValidationError as e:
        return error_response(ErrorCode.VALIDATION_ERROR, str(e.errors()), 400)

    conn = get_db()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""
                INSERT INTO trips
                (trip_reference, rider_reference, origin_zone, destination_zone, tariff_code, status, fare_status)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                RETURNING id, trip_reference, rider_reference, origin_zone, destination_zone,
                          tariff_code, driver_id, status, fare_status, actual_distance_m,
                          actual_duration_seconds, created_at
            """, (
                data.trip_reference, data.rider_reference, data.origin_zone,
                data.destination_zone, data.tariff_code,
                TripStatus.REQUESTED, FareStatus.NOT_REQUESTED
            ))
            row = cur.fetchone()
            conn.commit()
            return jsonify(trip_to_dict(row)), 201
    except psycopg2.IntegrityError:
        conn.rollback()
        return error_response(ErrorCode.DUPLICATE_TRIP, 'Trip with this reference already exists', 409)
    except Exception as e:
        conn.rollback()
        return error_response(ErrorCode.INTERNAL_ERROR, str(e), 500)


@app.route('/api/v1/trips/<int:trip_id>', methods=['GET'])
def get_trip(trip_id):
    """Получение информации о поездке"""
    conn = get_db()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            row = get_trip_from_db(cur, trip_id)
            if not row:
                return error_response(ErrorCode.TRIP_NOT_FOUND, 'Trip not found', 404)
            return jsonify(trip_to_dict(row))
    except Exception as e:
        return error_response(ErrorCode.INTERNAL_ERROR, str(e), 500)


@app.get('/api/v1/trips')
def list_trips():
    with get_db().cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute('SELECT * FROM trips ORDER BY id')
        return jsonify([trip_to_dict(row) for row in cur.fetchall()])


@app.patch('/api/v1/trips/<int:trip_id>')
def update_trip(trip_id):
    try:
        data = TripPatch.model_validate(request.get_json(silent=True))
    except ValidationError as exc:
        return error_response(ErrorCode.VALIDATION_ERROR, str(exc), 400)
    changes = data.model_dump(exclude_unset=True)
    if not changes or None in changes.values():
        return error_response(ErrorCode.VALIDATION_ERROR, 'Provide at least one field. Null values are invalid.', 400)

    with get_db() as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        row = get_trip_from_db(cur, trip_id, for_update=True)
        if row is None:
            return error_response(ErrorCode.TRIP_NOT_FOUND, 'Trip not found', 404)
        if row['status'] != TripStatus.REQUESTED:
            return error_response(ErrorCode.INVALID_TRANSITION, 'Only requested trips can be edited', 409)
        cur.execute(
            '''
            UPDATE trips
            SET rider_reference = COALESCE(%s, rider_reference),
                origin_zone = COALESCE(%s, origin_zone),
                destination_zone = COALESCE(%s, destination_zone),
                tariff_code = COALESCE(%s, tariff_code)
            WHERE id = %s
            RETURNING *
            ''',
            (data.rider_reference, data.origin_zone, data.destination_zone, data.tariff_code, trip_id),
        )
        return jsonify(trip_to_dict(cur.fetchone()))


@app.delete('/api/v1/trips/<int:trip_id>')
def delete_trip(trip_id):
    with get_db() as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        row = get_trip_from_db(cur, trip_id, for_update=True)
        if row is None:
            return error_response(ErrorCode.TRIP_NOT_FOUND, 'Trip not found', 404)
        if row['status'] != TripStatus.REQUESTED or row['driver_id'] is not None:
            return error_response(ErrorCode.INVALID_TRANSITION, 'Only requested trips without a driver can be deleted', 409)
        cur.execute('DELETE FROM trips WHERE id = %s', (trip_id,))
    return '', 204


@app.route('/api/v1/trips/<int:trip_id>/assign', methods=['POST'])
def assign_trip(trip_id):
    """Назначение водителя на поездку"""
    try:
        data = TripAssign.model_validate(request.get_json(silent=True))
    except ValidationError as e:
        return error_response(ErrorCode.VALIDATION_ERROR, str(e.errors()), 400)

    conn = get_db()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            # Проверяем текущее состояние поездки
            row = get_trip_from_db(cur, trip_id, for_update=True)
            if not row:
                return error_response(ErrorCode.TRIP_NOT_FOUND, 'Trip not found', 404)

            if row['status'] != TripStatus.REQUESTED:
                return error_response(
                    ErrorCode.INVALID_TRANSITION,
                    f'Cannot assign: trip status is {row["status"]}',
                    409
                )

            if row['driver_id'] is not None:
                return error_response(
                    ErrorCode.DRIVER_ALREADY_ASSIGNED,
                    'Driver already assigned to this trip',
                    409
                )

            # Вызываем Drivers Service с correlation_id
            correlation_id = str(uuid.uuid4())
            headers = {'X-Correlation-ID': correlation_id, 'Content-Type': 'application/json'}

            try:
                response = requests.post(
                    f'{DRIVERS_SERVICE_URL}/internal/v1/drivers/{data.driver_id}/assign',
                    json={'trip_id': trip_id},
                    headers=headers,
                    timeout=HTTP_TIMEOUT
                )
            except requests.exceptions.Timeout:
                return error_response(ErrorCode.DRIVERS_SERVICE_TIMEOUT, 'Drivers service timeout', 504)
            except requests.exceptions.ConnectionError:
                return error_response(ErrorCode.DRIVERS_SERVICE_UNAVAILABLE, 'Drivers service unavailable', 503)
            except requests.exceptions.RequestException as e:
                return error_response(ErrorCode.DRIVERS_SERVICE_ERROR, str(e), 500)

            if response.status_code != 200:
                try:
                    err = response.json()
                    err_msg = err.get('error', {}).get('message', 'Unknown error')
                    err_code_str = err.get('error', {}).get('code', 'DRIVER_ASSIGNMENT_FAILED')
                except Exception:
                    err_msg = response.text[:200]
                    err_code_str = 'DRIVER_ASSIGNMENT_FAILED'

                # Правильная проверка: пытаемся создать Enum из строки
                try:
                    valid_code = ErrorCode(err_code_str)
                except ValueError:
                    valid_code = ErrorCode.DRIVER_ASSIGNMENT_FAILED

                return error_response(valid_code, err_msg, response.status_code)

            # Обновляем поездку — атомарно
            cur.execute("""
                UPDATE trips
                SET driver_id = %s, status = %s
                WHERE id = %s AND status = %s
                RETURNING id, trip_reference, rider_reference, origin_zone, destination_zone,
                          tariff_code, driver_id, status, fare_status, actual_distance_m,
                          actual_duration_seconds, created_at
            """, (data.driver_id, TripStatus.DRIVER_ASSIGNED, trip_id, TripStatus.REQUESTED))

            updated_row = cur.fetchone()
            if not updated_row:
                conn.rollback()
                return error_response(ErrorCode.INTERNAL_ERROR, 'Failed to update trip after driver assignment', 500)

            conn.commit()
            return jsonify(trip_to_dict(updated_row))

    except Exception as e:
        conn.rollback()
        return error_response(ErrorCode.INTERNAL_ERROR, str(e), 500)


@app.route('/api/v1/trips/<int:trip_id>/start', methods=['POST'])
def start_trip(trip_id):
    """Начало поездки"""
    conn = get_db()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            row = get_trip_from_db(cur, trip_id, for_update=True)
            if not row:
                return error_response(ErrorCode.TRIP_NOT_FOUND, 'Trip not found', 404)

            if row['status'] != TripStatus.DRIVER_ASSIGNED:
                return error_response(
                    ErrorCode.INVALID_TRANSITION,
                    f'Cannot start: trip status is {row["status"]}',
                    409
                )

            if row['driver_id'] is None:
                return error_response(ErrorCode.NO_DRIVER_ASSIGNED, 'No driver assigned', 409)

            cur.execute("""
                UPDATE trips
                SET status = %s
                WHERE id = %s AND status = %s
                RETURNING id, trip_reference, rider_reference, origin_zone, destination_zone,
                          tariff_code, driver_id, status, fare_status, actual_distance_m,
                          actual_duration_seconds, created_at
            """, (TripStatus.IN_PROGRESS, trip_id, TripStatus.DRIVER_ASSIGNED))

            updated_row = cur.fetchone()
            if not updated_row:
                conn.rollback()
                return error_response(ErrorCode.INTERNAL_ERROR, 'Failed to start trip', 500)

            conn.commit()
            return jsonify(trip_to_dict(updated_row))

    except Exception as e:
        conn.rollback()
        return error_response(ErrorCode.INTERNAL_ERROR, str(e), 500)


@app.route('/api/v1/trips/<int:trip_id>/complete', methods=['POST'])
def complete_trip(trip_id):
    """Завершение поездки с расчётом стоимости и освобождением водителя"""
    try:
        data = TripComplete.model_validate(request.get_json(silent=True))
    except ValidationError as e:
        return error_response(ErrorCode.VALIDATION_ERROR, str(e.errors()), 400)

    conn = get_db()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            row = get_trip_from_db(cur, trip_id, for_update=True)
            if not row:
                return error_response(ErrorCode.TRIP_NOT_FOUND, 'Trip not found', 404)

            if row['status'] != TripStatus.IN_PROGRESS:
                return error_response(
                    ErrorCode.INVALID_TRANSITION,
                    f'Cannot complete: trip status is {row["status"]}',
                    409
                )

            # Атомарно завершаем поездку
            cur.execute("""
                UPDATE trips
                SET status = %s,
                    actual_distance_m = %s,
                    actual_duration_seconds = %s,
                    fare_status = %s
                WHERE id = %s AND status = %s
                RETURNING id, trip_reference, rider_reference, origin_zone, destination_zone,
                          tariff_code, driver_id, status, fare_status, actual_distance_m,
                          actual_duration_seconds, created_at
            """, (
                TripStatus.COMPLETED,
                data.actual_distance_m,
                data.actual_duration_seconds,
                FareStatus.PENDING,
                trip_id,
                TripStatus.IN_PROGRESS
            ))

            updated_row = cur.fetchone()
            if not updated_row:
                conn.rollback()
                return error_response(ErrorCode.TRIP_ALREADY_COMPLETED, 'Trip already completed or not in progress', 409)

            conn.commit()

            # После фиксации в БД — вызываем внешние сервисы
            correlation_id = str(uuid.uuid4())
            headers = {'X-Correlation-ID': correlation_id, 'Content-Type': 'application/json'}

            # 1. Отправляем событие в Pricing
            event_id = str(uuid.uuid4())
            pricing_success = False

            try:
                event_data = {
                    'event_id': event_id,
                    'event_type': 'TripCompleted',
                    'trip_id': trip_id,
                    'tariff_code': row['tariff_code'],
                    'actual_distance_m': data.actual_distance_m,
                    'actual_duration_seconds': data.actual_duration_seconds,
                    'completed_at': datetime.utcnow().isoformat() + 'Z'
                }

                pricing_response = requests.post(
                    f'{PRICING_SERVICE_URL}/internal/v1/events/trip-completed',
                    json=event_data,
                    headers=headers,
                    timeout=HTTP_TIMEOUT
                )

                # Обработка ответа от Pricing
                if pricing_response.status_code == 201:
                    pricing_success = True
                elif pricing_response.status_code == 409:
                    # Идемпотентность: событие уже обработано, fare уже существует
                    pricing_success = True
                else:
                    # Любая другая ошибка — fare_status останется pending
                    pricing_success = False

                # Если pricing успешен — обновляем fare_status В ТРАНЗАКЦИИ
                if pricing_success:
                    try:
                        with conn.cursor() as cur2:
                            cur2.execute(
                                "UPDATE trips SET fare_status = %s WHERE id = %s",
                                (FareStatus.CALCULATED, trip_id)
                            )
                            conn.commit()
                    except Exception:
                        conn.rollback()
                elif pricing_response.status_code == 409:
                    # Идемпотентность — событие уже обработано
                    pricing_success = True
            except requests.exceptions.Timeout:
                pass  # fare_status остаётся pending
            except requests.exceptions.ConnectionError:
                pass  # fare_status остаётся pending
            except Exception:
                pass  # fare_status остаётся pending

            # 2. Освобождаем водителя (идемпотентно)
            if row['driver_id'] is not None:
                try:
                    requests.post(
                        f'{DRIVERS_SERVICE_URL}/internal/v1/drivers/{row["driver_id"]}/release',
                        json={'trip_id': trip_id},
                        headers=headers,
                        timeout=HTTP_TIMEOUT
                    )
                except Exception:
                    pass  # Водитель останется в driver_release_pending

            # Перечитываем финальное состояние
            with conn.cursor(cursor_factory=RealDictCursor) as cur2:
                final_row = get_trip_from_db(cur2, trip_id)

            return jsonify(trip_to_dict(final_row))

    except Exception as e:
        conn.rollback()
        return error_response(ErrorCode.INTERNAL_ERROR, str(e), 500)


@app.route('/api/v1/trips/<int:trip_id>/cancel', methods=['POST'])
def cancel_trip(trip_id):
    """Отмена поездки"""
    conn = get_db()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            row = get_trip_from_db(cur, trip_id, for_update=True)
            if not row:
                return error_response(ErrorCode.TRIP_NOT_FOUND, 'Trip not found', 404)

            if row['status'] not in [TripStatus.REQUESTED, TripStatus.DRIVER_ASSIGNED]:
                return error_response(
                    ErrorCode.INVALID_TRANSITION,
                    f'Cannot cancel: trip status is {row["status"]}',
                    409
                )

            # Если водитель назначен — освобождаем его
            if row['driver_id'] is not None and row['status'] == TripStatus.DRIVER_ASSIGNED:
                correlation_id = str(uuid.uuid4())
                headers = {'X-Correlation-ID': correlation_id, 'Content-Type': 'application/json'}
                try:
                    requests.post(
                        f'{DRIVERS_SERVICE_URL}/internal/v1/drivers/{row["driver_id"]}/release',
                        json={'trip_id': trip_id},
                        headers=headers,
                        timeout=HTTP_TIMEOUT
                    )
                except Exception:
                    pass  # Не блокируем отмену из-за недоступности Drivers

            # Атомарно отменяем поездку
            cur.execute("""
                UPDATE trips
                SET status = %s
                WHERE id = %s AND status IN (%s, %s)
                RETURNING id, trip_reference, rider_reference, origin_zone, destination_zone,
                          tariff_code, driver_id, status, fare_status, actual_distance_m,
                          actual_duration_seconds, created_at
            """, (TripStatus.CANCELLED, trip_id, TripStatus.REQUESTED, TripStatus.DRIVER_ASSIGNED))

            updated_row = cur.fetchone()
            if not updated_row:
                conn.rollback()
                return error_response(ErrorCode.INTERNAL_ERROR, 'Failed to cancel trip', 500)

            conn.commit()
            return jsonify(trip_to_dict(updated_row))

    except Exception as e:
        conn.rollback()
        return error_response(ErrorCode.INTERNAL_ERROR, str(e), 500)


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000, debug=False)
