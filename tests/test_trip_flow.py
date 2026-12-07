import requests
from conftest import DRIVERS, PRICING, TRIPS


def test_happy_path(driver, trip):
    tid, did = trip['id'], driver['id']
    assert requests.post(f'{TRIPS}/api/v1/trips/{tid}/assign',
                         json={'driver_id': did}).status_code == 200
    assert requests.post(f'{TRIPS}/api/v1/trips/{tid}/start').status_code == 200
    r = requests.post(f'{TRIPS}/api/v1/trips/{tid}/complete',
                      json={'actual_distance_m': 12500, 'actual_duration_seconds': 1500})
    assert r.status_code == 200
    assert r.json()['status'] == 'completed'
    assert r.json()['fare_status'] == 'calculated'


def test_fare_calculation(driver, trip):
    """13 км × 2500 + 25 мин × 500 + 10000 = 55000"""
    tid, did = trip['id'], driver['id']
    requests.post(f'{TRIPS}/api/v1/trips/{tid}/assign', json={'driver_id': did})
    requests.post(f'{TRIPS}/api/v1/trips/{tid}/start')
    requests.post(f'{TRIPS}/api/v1/trips/{tid}/complete',
                  json={'actual_distance_m': 12500, 'actual_duration_seconds': 1500})
    fare = requests.get(f'{PRICING}/api/v1/trips/{tid}/fare').json()
    assert fare['distance_units'] == 13
    assert fare['duration_units'] == 25
    assert fare['amount_minor'] == 55000


def test_driver_double_assign_fails(driver, trip):
    """Водитель нельзя назначить на две поездки одновременно."""
    did = driver['id']
    r1 = requests.post(f'{TRIPS}/api/v1/trips/{trip["id"]}/assign', json={'driver_id': did})
    assert r1.status_code == 200
    trip2 = requests.post(f'{TRIPS}/api/v1/trips', json={
        'trip_reference': 't2-' + str(did), 'rider_reference': 'r', 'origin_zone': 'A',
        'destination_zone': 'B', 'tariff_code': 'TEST-STANDARD'}).json()
    r2 = requests.post(f'{TRIPS}/api/v1/trips/{trip2["id"]}/assign', json={'driver_id': did})
    assert r2.status_code == 409
    assert r2.json()['error']['code'] == 'DRIVER_NOT_AVAILABLE'


def test_cancel_releases_driver(driver, trip):
    did = driver['id']
    requests.post(f'{TRIPS}/api/v1/trips/{trip["id"]}/assign', json={'driver_id': did})
    requests.post(f'{TRIPS}/api/v1/trips/{trip["id"]}/cancel')
    assert requests.get(f'{DRIVERS}/api/v1/drivers/{did}').json()['status'] == 'available'


def test_duplicate_complete_no_new_fare(driver, trip):
    tid, did = trip['id'], driver['id']
    requests.post(f'{TRIPS}/api/v1/trips/{tid}/assign', json={'driver_id': did})
    requests.post(f'{TRIPS}/api/v1/trips/{tid}/start')
    requests.post(f'{TRIPS}/api/v1/trips/{tid}/complete',
                  json={'actual_distance_m': 5000, 'actual_duration_seconds': 600})
    # повторный complete → 409, новый расчёт не создаётся
    r = requests.post(f'{TRIPS}/api/v1/trips/{tid}/complete',
                      json={'actual_distance_m': 99999, 'actual_duration_seconds': 9999})
    assert r.status_code == 409
