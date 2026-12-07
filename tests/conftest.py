import pytest
import requests
import uuid


DRIVERS = 'http://localhost:5001'
PRICING = 'http://localhost:5002'
TRIPS = 'http://localhost:5003'


def _alive(url):
    try:
        requests.get(url + '/health', timeout=2)
        return True
    except Exception:
        return False


@pytest.fixture(scope='session')
def services_up():
    if not all(_alive(u) for u in (DRIVERS, PRICING, TRIPS)):
        pytest.skip('Сервисы не запущены — поднимите docker-compose up')


@pytest.fixture(scope='session')
def tariff(services_up):
    code = 'TEST-STANDARD'
    payload = {'code': code, 'base_fare_minor': 10000, 'per_km_minor': 2500,
               'per_minute_minor': 500, 'minimum_fare_minor': 15000, 'currency': 'RUB'}
    r = requests.post(f'{PRICING}/api/v1/tariffs', json=payload)
    assert r.status_code in (201, 409)  # 409 = уже есть (идемпотентно)
    return code


@pytest.fixture
def driver(services_up):
    payload = {'driver_reference': f'drv-{uuid.uuid4().hex[:8]}',
               'display_name': 'Test Driver', 'vehicle_reference': 'veh-1',
               'vehicle_type': 'sedan'}
    r = requests.post(f'{DRIVERS}/api/v1/drivers', json=payload)
    assert r.status_code == 201
    return r.json()


@pytest.fixture
def trip(services_up, tariff):
    payload = {'trip_reference': f'trip-{uuid.uuid4().hex[:8]}',
               'rider_reference': 'rider-1', 'origin_zone': 'A',
               'destination_zone': 'B', 'tariff_code': tariff}
    r = requests.post(f'{TRIPS}/api/v1/trips', json=payload)
    assert r.status_code == 201
    return r.json()
