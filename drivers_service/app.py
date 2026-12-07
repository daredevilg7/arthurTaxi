import os
from enum import Enum

from dotenv import load_dotenv
from flask import Flask, g, jsonify, request
from flask_cors import CORS
from psycopg2 import errors, pool
from psycopg2.extras import RealDictCursor
from pydantic import BaseModel, ConfigDict, Field, ValidationError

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

DRIVER_COLUMNS = (
    'id, driver_reference, display_name, vehicle_reference, '
    'vehicle_type, status, current_trip_id'
)


class EditableDriverStatus(str, Enum):
    AVAILABLE = 'available'
    OFFLINE = 'offline'
    BLOCKED = 'blocked'


class DriverCreate(BaseModel):
    driver_reference: str = Field(max_length=100)
    display_name: str = Field(max_length=100)
    vehicle_reference: str = Field(max_length=100)
    vehicle_type: str = Field(max_length=50)


class DriverPatch(BaseModel):
    model_config = ConfigDict(extra='forbid')

    display_name: str | None = Field(default=None, max_length=100)
    vehicle_reference: str | None = Field(default=None, max_length=100)
    vehicle_type: str | None = Field(default=None, max_length=50)
    status: EditableDriverStatus | None = None


class TripAssignment(BaseModel):
    trip_id: int = Field(ge=1, le=2147483647)


@app.teardown_appcontext
def close_connection(exception):
    conn = g.pop('db', None)
    if conn is not None:
        db_pool.putconn(conn)


def get_db():
    if 'db' not in g:
        g.db = db_pool.getconn()
    return g.db


def error_response(code, message, status):
    return jsonify({'error': {'code': code, 'message': message}}), status


def init_db():
    conn = db_pool.getconn()
    try:
        with conn, conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS drivers (
                    id SERIAL PRIMARY KEY,
                    driver_reference VARCHAR(100) UNIQUE NOT NULL,
                    display_name VARCHAR(100) NOT NULL,
                    vehicle_reference VARCHAR(100) NOT NULL,
                    vehicle_type VARCHAR(50) NOT NULL,
                    status VARCHAR(20) DEFAULT 'available' NOT NULL,
                    current_trip_id INTEGER,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
    finally:
        db_pool.putconn(conn)


init_db()


@app.get('/health')
def health():
    return jsonify({'status': 'healthy', 'service': 'drivers_service'})


@app.get('/api/v1/drivers')
def get_drivers():
    with get_db().cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(f'SELECT {DRIVER_COLUMNS} FROM drivers ORDER BY id')
        return jsonify(cur.fetchall())


@app.post('/api/v1/drivers')
def create_driver():
    try:
        data = DriverCreate.model_validate(request.get_json(silent=True))
    except ValidationError as exc:
        return error_response('VALIDATION_ERROR', str(exc), 400)

    try:
        with get_db() as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(f"""
                INSERT INTO drivers
                    (driver_reference, display_name, vehicle_reference, vehicle_type)
                VALUES (%(driver_reference)s, %(display_name)s, %(vehicle_reference)s, %(vehicle_type)s)
                RETURNING {DRIVER_COLUMNS}
            """, data.model_dump())
            return jsonify(cur.fetchone()), 201
    except errors.UniqueViolation:
        return error_response('DUPLICATE_DRIVER', 'Driver already exists', 409)


@app.get('/api/v1/drivers/<int:driver_id>')
def get_driver(driver_id):
    with get_db().cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(f'SELECT {DRIVER_COLUMNS} FROM drivers WHERE id = %s', (driver_id,))
        driver = cur.fetchone()
        if driver is None:
            return error_response('DRIVER_NOT_FOUND', 'Driver not found', 404)
        return jsonify(driver)


@app.patch('/api/v1/drivers/<int:driver_id>')
def update_driver(driver_id):
    try:
        data = DriverPatch.model_validate(request.get_json(silent=True))
    except ValidationError as exc:
        return error_response('VALIDATION_ERROR', str(exc), 400)
    changes = data.model_dump(exclude_unset=True, mode='json')
    if not changes or None in changes.values():
        return error_response('VALIDATION_ERROR', 'Provide at least one field. Null values are invalid.', 400)

    with get_db() as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute('SELECT status, current_trip_id FROM drivers WHERE id = %s FOR UPDATE', (driver_id,))
        driver = cur.fetchone()
        if driver is None:
            return error_response('DRIVER_NOT_FOUND', 'Driver not found', 404)
        if 'status' in changes and (driver['status'] == 'on_trip' or driver['current_trip_id'] is not None):
            return error_response('DRIVER_ON_TRIP', 'Cannot change status during a trip', 409)

        cur.execute(f"""
            UPDATE drivers
            SET display_name = COALESCE(%s, display_name),
                vehicle_reference = COALESCE(%s, vehicle_reference),
                vehicle_type = COALESCE(%s, vehicle_type),
                status = COALESCE(%s, status)
            WHERE id = %s
            RETURNING {DRIVER_COLUMNS}
        """, (data.display_name, data.vehicle_reference, data.vehicle_type, changes.get('status'), driver_id))
        return jsonify(cur.fetchone())


@app.delete('/api/v1/drivers/<int:driver_id>')
def delete_driver(driver_id):
    with get_db() as conn, conn.cursor() as cur:
        cur.execute('SELECT status, current_trip_id FROM drivers WHERE id = %s FOR UPDATE', (driver_id,))
        driver = cur.fetchone()
        if driver is None:
            return error_response('DRIVER_NOT_FOUND', 'Driver not found', 404)
        if driver[0] == 'on_trip' or driver[1] is not None:
            return error_response('DRIVER_ON_TRIP', 'Cannot delete a driver assigned to a trip', 409)
        cur.execute('DELETE FROM drivers WHERE id = %s', (driver_id,))
    return '', 204


@app.post('/internal/v1/drivers/<int:driver_id>/assign')
def assign_driver(driver_id):
    try:
        data = TripAssignment.model_validate(request.get_json(silent=True))
    except ValidationError as exc:
        return error_response('VALIDATION_ERROR', str(exc), 400)

    with get_db() as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(f"""
            UPDATE drivers
            SET status = 'on_trip', current_trip_id = %s
            WHERE id = %s AND status = 'available' AND current_trip_id IS NULL
            RETURNING {DRIVER_COLUMNS}
        """, (data.trip_id, driver_id))
        driver = cur.fetchone()
        if driver is None:
            return error_response('DRIVER_NOT_AVAILABLE', 'Driver is not available or not found', 409)
        return jsonify(driver)


@app.post('/internal/v1/drivers/<int:driver_id>/release')
def release_driver(driver_id):
    trip_id = None
    if request.get_data():
        try:
            trip_id = TripAssignment.model_validate(request.get_json(silent=True)).trip_id
        except ValidationError as exc:
            return error_response('VALIDATION_ERROR', str(exc), 400)

    with get_db() as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(f'SELECT {DRIVER_COLUMNS} FROM drivers WHERE id = %s FOR UPDATE', (driver_id,))
        driver = cur.fetchone()
        if driver is None:
            return error_response('DRIVER_NOT_FOUND', 'Driver not found', 404)
        if driver['status'] == 'on_trip' and (trip_id is None or driver['current_trip_id'] == trip_id):
            cur.execute(f"""
                UPDATE drivers SET status = 'available', current_trip_id = NULL
                WHERE id = %s
                RETURNING {DRIVER_COLUMNS}
            """, (driver_id,))
            driver = cur.fetchone()
        return jsonify(driver)


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000, debug=False)
