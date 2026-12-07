import os
from datetime import datetime
from typing import Annotated
from psycopg2 import errors, pool
from psycopg2.extras import RealDictCursor
from flask import Flask, jsonify, request, g
from flask_cors import CORS
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from dotenv import load_dotenv


load_dotenv()

app = Flask(__name__)
CORS(app)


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


PgNonnegativeInt = Annotated[int, Field(ge=0, le=2147483647)]
TARIFF_COLUMNS = 'code, base_fare_minor, per_km_minor, per_minute_minor, minimum_fare_minor, currency'


class TariffCreate(BaseModel):
    code: str = Field(max_length=50, pattern=r'^[^/]+$')
    base_fare_minor: PgNonnegativeInt
    per_km_minor: PgNonnegativeInt
    per_minute_minor: PgNonnegativeInt
    minimum_fare_minor: PgNonnegativeInt
    currency: str = Field(default='RUB', max_length=10)


class TariffPatch(BaseModel):
    model_config = ConfigDict(extra='forbid')

    base_fare_minor: PgNonnegativeInt | None = None
    per_km_minor: PgNonnegativeInt | None = None
    per_minute_minor: PgNonnegativeInt | None = None
    minimum_fare_minor: PgNonnegativeInt | None = None
    currency: str | None = Field(default=None, max_length=10)


class TripCompletedEvent(BaseModel):
    event_id: str = Field(max_length=100)
    event_type: str = Field(max_length=50)
    trip_id: int = Field(ge=1, le=2147483647)
    tariff_code: str = Field(max_length=50)
    actual_distance_m: PgNonnegativeInt
    actual_duration_seconds: PgNonnegativeInt
    completed_at: datetime


def error_response(code, message, status):
    return jsonify({'error': {'code': code, 'message': message}}), status


def init_db():
    conn = db_pool.getconn()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS tariffs (
                    id SERIAL PRIMARY KEY,
                    code VARCHAR(50) UNIQUE NOT NULL,
                    base_fare_minor INTEGER NOT NULL,
                    per_km_minor INTEGER NOT NULL,
                    per_minute_minor INTEGER NOT NULL,
                    minimum_fare_minor INTEGER NOT NULL,
                    currency VARCHAR(10) DEFAULT 'RUB' NOT NULL,
                    archived BOOLEAN DEFAULT FALSE NOT NULL
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS fares (
                    id SERIAL PRIMARY KEY,
                    trip_id INTEGER UNIQUE NOT NULL,
                    distance_units INTEGER NOT NULL,
                    duration_units INTEGER NOT NULL,
                    amount_minor BIGINT NOT NULL,
                    currency VARCHAR(10) NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS events (
                    id SERIAL PRIMARY KEY,
                    event_id VARCHAR(100) UNIQUE NOT NULL,
                    event_type VARCHAR(50) NOT NULL,
                    trip_id INTEGER NOT NULL,
                    tariff_code VARCHAR(50) NOT NULL,
                    actual_distance_m INTEGER NOT NULL,
                    actual_duration_seconds INTEGER NOT NULL,
                    completed_at TIMESTAMP NOT NULL,
                    processed BOOLEAN DEFAULT FALSE,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            cur.execute('ALTER TABLE tariffs ADD COLUMN IF NOT EXISTS archived BOOLEAN DEFAULT FALSE NOT NULL')
            cur.execute('ALTER TABLE fares ALTER COLUMN amount_minor TYPE BIGINT')
            conn.commit()
    finally:
        db_pool.putconn(conn)


init_db()


@app.route('/health')
def health():
    return jsonify({'status': 'healthy', 'service': 'pricing_service'})


@app.get('/api/v1/tariffs')
def list_tariffs():
    with get_db().cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(f'SELECT {TARIFF_COLUMNS} FROM tariffs WHERE NOT archived ORDER BY code')
        return jsonify(cur.fetchall())


@app.post('/api/v1/tariffs')
def create_tariff():
    try:
        data = TariffCreate.model_validate(request.get_json(silent=True))
    except ValidationError as exc:
        return error_response('VALIDATION_ERROR', str(exc), 400)

    try:
        with get_db() as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(f'''
                INSERT INTO tariffs ({TARIFF_COLUMNS})
                VALUES (%(code)s, %(base_fare_minor)s, %(per_km_minor)s,
                        %(per_minute_minor)s, %(minimum_fare_minor)s, %(currency)s)
                RETURNING {TARIFF_COLUMNS}
            ''', data.model_dump())
            return jsonify(cur.fetchone()), 201
    except errors.UniqueViolation:
        return error_response('DUPLICATE_TARIFF', 'Tariff code is already in use', 409)


@app.get('/api/v1/tariffs/<tariff_code>')
def get_tariff(tariff_code):
    with get_db().cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(f'SELECT {TARIFF_COLUMNS} FROM tariffs WHERE code = %s AND NOT archived', (tariff_code,))
        tariff = cur.fetchone()
        if tariff is None:
            return error_response('TARIFF_NOT_FOUND', 'Tariff not found', 404)
        return jsonify(tariff)


@app.patch('/api/v1/tariffs/<tariff_code>')
def update_tariff(tariff_code):
    try:
        data = TariffPatch.model_validate(request.get_json(silent=True))
    except ValidationError as exc:
        return error_response('VALIDATION_ERROR', str(exc), 400)
    changes = data.model_dump(exclude_unset=True)
    if not changes or None in changes.values():
        return error_response('VALIDATION_ERROR', 'Provide at least one field. Null values are invalid.', 400)

    with get_db() as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(f'''
            UPDATE tariffs
            SET base_fare_minor = COALESCE(%(base_fare_minor)s, base_fare_minor),
                per_km_minor = COALESCE(%(per_km_minor)s, per_km_minor),
                per_minute_minor = COALESCE(%(per_minute_minor)s, per_minute_minor),
                minimum_fare_minor = COALESCE(%(minimum_fare_minor)s, minimum_fare_minor),
                currency = COALESCE(%(currency)s, currency)
            WHERE code = %(code)s AND NOT archived
            RETURNING {TARIFF_COLUMNS}
        ''', {**data.model_dump(), 'code': tariff_code})
        tariff = cur.fetchone()
        if tariff is None:
            return error_response('TARIFF_NOT_FOUND', 'Tariff not found', 404)
        return jsonify(tariff)


@app.delete('/api/v1/tariffs/<tariff_code>')
def delete_tariff(tariff_code):
    with get_db() as conn, conn.cursor() as cur:
        cur.execute(
            'UPDATE tariffs SET archived = TRUE WHERE code = %s AND NOT archived RETURNING code',
            (tariff_code,),
        )
        if cur.fetchone() is None:
            return error_response('TARIFF_NOT_FOUND', 'Tariff not found', 404)
    return '', 204


@app.route('/internal/v1/events/trip-completed', methods=['POST'])
def process_trip_completed():
    try:
        data = TripCompletedEvent.model_validate(request.get_json(silent=True))
    except ValidationError as exc:
        return error_response('VALIDATION_ERROR', str(exc), 400)

    try:
        with get_db() as conn, conn.cursor() as cur:
            # Идемпотентность по event_id
            cur.execute("SELECT processed FROM events WHERE event_id = %s", (data.event_id,))
            existing_event = cur.fetchone()
            if existing_event:
                if existing_event[0]:
                    # Событие уже обработано - возвращаем существующий fare
                    cur.execute("""
                        SELECT trip_id, distance_units, duration_units, amount_minor, currency
                        FROM fares WHERE trip_id = %s
                    """, (data.trip_id,))
                    fare_row = cur.fetchone()
                    if fare_row:
                        fare = {
                            'trip_id': fare_row[0],
                            'distance_units': fare_row[1],
                            'duration_units': fare_row[2],
                            'amount_minor': fare_row[3],
                            'currency': fare_row[4]
                        }
                        return jsonify(fare)
                conn.rollback()
                return jsonify({'error': {'code': 'EVENT_ALREADY_EXISTS', 'message': 'Event already exists but not processed'}}), 409

            # Уникальность расчёта по trip_id
            cur.execute("SELECT trip_id FROM fares WHERE trip_id = %s", (data.trip_id,))
            if cur.fetchone():
                conn.rollback()
                return jsonify({'error': {'code': 'FARE_ALREADY_EXISTS', 'message': 'Fare already calculated for this trip'}}), 409

            # Получаем тариф
            cur.execute("""
                SELECT base_fare_minor, per_km_minor, per_minute_minor,
                       minimum_fare_minor, currency
                FROM tariffs WHERE code = %s
            """, (data.tariff_code,))
            tariff = cur.fetchone()
            if not tariff:
                conn.rollback()
                return jsonify({'error': {'code': 'TARIFF_NOT_FOUND', 'message': 'Tariff not found'}}), 404

            # Рассчитываем стоимость
            distance_units = (data.actual_distance_m + 999) // 1000
            duration_units = (data.actual_duration_seconds + 59) // 60

            amount = (tariff[0] + distance_units * tariff[1] + duration_units * tariff[2])
            final_amount = max(amount, tariff[3])

            # Атомарно сохраняем событие и расчёт
            cur.execute("""
                INSERT INTO events
                (event_id, event_type, trip_id, tariff_code, actual_distance_m,
                 actual_duration_seconds, completed_at, processed)
                VALUES (%s, %s, %s, %s, %s, %s, %s, TRUE)
            """, (data.event_id, data.event_type, data.trip_id, data.tariff_code,
                  data.actual_distance_m, data.actual_duration_seconds, data.completed_at))

            cur.execute("""
                INSERT INTO fares
                (trip_id, distance_units, duration_units, amount_minor, currency)
                VALUES (%s, %s, %s, %s, %s)
                RETURNING trip_id, distance_units, duration_units, amount_minor, currency
            """, (data.trip_id, distance_units, duration_units, final_amount, tariff[4]))

            fare_row = cur.fetchone()
            conn.commit()

            fare = {
                'trip_id': fare_row[0],
                'distance_units': fare_row[1],
                'duration_units': fare_row[2],
                'amount_minor': fare_row[3],
                'currency': fare_row[4]
            }
        return jsonify(fare), 201
    except errors.UniqueViolation:
        return error_response('FARE_ALREADY_EXISTS', 'Fare or completion event already exists', 409)


@app.route('/api/v1/trips/<int:trip_id>/fare', methods=['GET'])
def get_fare(trip_id):
    conn = get_db()
    with conn.cursor() as cur:
        cur.execute("""
            SELECT trip_id, distance_units, duration_units, amount_minor, currency
            FROM fares WHERE trip_id = %s
        """, (trip_id,))
        row = cur.fetchone()
        if not row:
            return jsonify({'error': {'code': 'FARE_NOT_FOUND', 'message': 'Fare not found'}}), 404
        fare = {
            'trip_id': row[0],
            'distance_units': row[1],
            'duration_units': row[2],
            'amount_minor': row[3],
            'currency': row[4]
        }
    return jsonify(fare)


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000, debug=False)
