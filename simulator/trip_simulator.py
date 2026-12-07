import requests
import uuid
import time
import sys


DRIVERS_URL = 'http://localhost:5001'
TRIPS_URL = 'http://localhost:5003'
PRICING_URL = 'http://localhost:5002'


def create_driver():
    driver_data = {
        'driver_reference': f'driver-test-{uuid.uuid4().hex[:8]}',
        'display_name': 'Учебный Водитель',
        'vehicle_reference': f'vehicle-test-{uuid.uuid4().hex[:8]}',
        'vehicle_type': 'sedan'
    }
    response = requests.post(f'{DRIVERS_URL}/api/v1/drivers', json=driver_data)
    if response.status_code == 201:
        print(f'✅ Водитель создан: {response.json()}')
        return response.json()
    else:
        print(f'❌ Ошибка создания водителя: {response.json()}')
        return None


def create_tariff():
    tariff_data = {
        'code': 'TEST-STANDARD',
        'base_fare_minor': 10000,
        'per_km_minor': 2500,
        'per_minute_minor': 500,
        'minimum_fare_minor': 15000,
        'currency': 'RUB'
    }
    response = requests.post(f'{PRICING_URL}/api/v1/tariffs', json=tariff_data)
    if response.status_code == 201:
        print(f'✅ Тариф создан: {response.json()}')
        return response.json()
    else:
        print(f'❌ Ошибка создания тарифа: {response.json()}')
        return None


def create_trip():
    trip_data = {
        'trip_reference': f'TRIP-TEST-{uuid.uuid4().hex[:8]}',
        'rider_reference': 'rider-test-001',
        'origin_zone': 'ZONE-A',
        'destination_zone': 'ZONE-B',
        'tariff_code': 'TEST-STANDARD'
    }
    response = requests.post(f'{TRIPS_URL}/api/v1/trips', json=trip_data)
    if response.status_code == 201:
        print(f'✅ Поездка создана: {response.json()}')
        return response.json()
    else:
        print(f'❌ Ошибка создания поездки: {response.json()}')
        return None


def assign_driver(trip_id, driver_id):
    response = requests.post(
        f'{TRIPS_URL}/api/v1/trips/{trip_id}/assign',
        json={'driver_id': driver_id}
    )
    if response.status_code == 200:
        print(f'✅ Водитель назначен: {response.json()}')
        return response.json()
    else:
        print(f'❌ Ошибка назначения: {response.json()}')
        return None


def start_trip(trip_id):
    response = requests.post(f'{TRIPS_URL}/api/v1/trips/{trip_id}/start')
    if response.status_code == 200:
        print(f'✅ Поездка начата: {response.json()}')
        return response.json()
    else:
        print(f'❌ Ошибка начала: {response.json()}')
        return None


def complete_trip(trip_id, distance_m, duration_sec):
    response = requests.post(
        f'{TRIPS_URL}/api/v1/trips/{trip_id}/complete',
        json={
            'actual_distance_m': distance_m,
            'actual_duration_seconds': duration_sec
        }
    )
    if response.status_code == 200:
        print(f'✅ Поездка завершена: {response.json()}')
        return response.json()
    else:
        print(f'❌ Ошибка завершения: {response.json()}')
        return None


def get_fare(trip_id):
    response = requests.get(f'{PRICING_URL}/api/v1/trips/{trip_id}/fare')
    if response.status_code == 200:
        print(f'✅ Стоимость: {response.json()}')
        return response.json()
    else:
        print(f'❌ Ошибка получения стоимости: {response.json()}')
        return None


def cancel_trip(trip_id):
    response = requests.post(f'{TRIPS_URL}/api/v1/trips/{trip_id}/cancel')
    if response.status_code == 200:
        print(f'✅ Поездка отменена: {response.json()}')
        return response.json()
    else:
        print(f'❌ Ошибка отмены: {response.json()}')
        return None


def normal_trip():
    print('\n=== Нормальный сценарий поездки ===')
    driver = create_driver()
    if not driver:
        return
    create_tariff()
    trip = create_trip()
    if not trip:
        return
    trip_id = trip['id']
    driver_id = driver['id']
    assign_driver(trip_id, driver_id)
    start_trip(trip_id)
    complete_trip(trip_id, 12500, 1500)
    time.sleep(1)
    get_fare(trip_id)


def duplicate_completion():
    print('\n=== Повторное завершение ===')
    driver = create_driver()
    if not driver:
        return
    trip = create_trip()
    if not trip:
        return
    trip_id = trip['id']
    driver_id = driver['id']
    assign_driver(trip_id, driver_id)
    start_trip(trip_id)
    complete_trip(trip_id, 10000, 1200)
    print('\nПопытка повторного завершения...')
    complete_trip(trip_id, 10000, 1200)


def pricing_unavailable():
    print('\n=== Pricing недоступен ===')
    driver = create_driver()
    if not driver:
        return
    trip = create_trip()
    if not trip:
        return
    trip_id = trip['id']
    driver_id = driver['id']
    assign_driver(trip_id, driver_id)
    start_trip(trip_id)
    print('Завершаем поездку (Pricing будет недоступен)...')
    complete_trip(trip_id, 8000, 900)
    print('\nПроверяем статус поездки...')
    response = requests.get(f'{TRIPS_URL}/api/v1/trips/{trip_id}')
    print(f'Статус: {response.json()}')


def driver_already_assigned():
    print('\n=== Водитель уже назначен ===')
    driver = create_driver()
    if not driver:
        return
    trip1 = create_trip()
    trip2 = create_trip()
    if not trip1 or not trip2:
        return
    trip1_id = trip1['id']
    trip2_id = trip2['id']
    driver_id = driver['id']
    print('Назначаем водителя на первую поездку...')
    assign_driver(trip1_id, driver_id)
    print('\nПытаемся назначить того же водителя на вторую поездку...')
    assign_driver(trip2_id, driver_id)


def cancel_assigned_trip():
    print('\n=== Отмена назначенной поездки ===')
    driver = create_driver()
    if not driver:
        return
    trip = create_trip()
    if not trip:
        return
    trip_id = trip['id']
    driver_id = driver['id']
    assign_driver(trip_id, driver_id)
    print('\nОтменяем поездку...')
    cancel_trip(trip_id)
    print('\nПроверяем статус водителя...')
    response = requests.get(f'{DRIVERS_URL}/api/v1/drivers/{driver_id}')
    print(f'Водитель: {response.json()}')


if __name__ == '__main__':
    if len(sys.argv) < 2:
        print('Использование: python trip_simulator.py <scenario>')
        print('Сценарии: normal_trip, duplicate_completion, pricing_unavailable, driver_already_assigned, cancel_assigned_trip')
        sys.exit(1)

    scenario = sys.argv[1]
    scenarios = {
        'normal_trip': normal_trip,
        'duplicate_completion': duplicate_completion,
        'pricing_unavailable': pricing_unavailable,
        'driver_already_assigned': driver_already_assigned,
        'cancel_assigned_trip': cancel_assigned_trip
    }

    if scenario in scenarios:
        scenarios[scenario]()
    else:
        print(f'Неизвестный сценарий: {scenario}')
        sys.exit(1)
