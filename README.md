# Рацион

Учебное веб-приложение для оптимизации рационов кормления по трём группам продуктивности. Обученная Ridge-модель прогнозирует удой на следующий день, а SciPy рассчитывает минимальную стоимость допустимого рациона. Дашборд показывает экономию, историю, детали групп и предупреждения.

## Запуск

Python 3.11+ и SQLite 3.35+. Из корня репозитория:

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m uvicorn backend.main:app --host 127.0.0.1 --port 8010
```

Откройте [дашборд](http://127.0.0.1:8010/). Для проверки прогноза выберите 07.12.2021 и сравните режимы по факту и по прогнозу. При первом запуске четыре CSV загружаются в локальную SQLite. [API](http://127.0.0.1:8010/docs) · [Данные и лицензия](dataset_scenario_3/README.md) · [Обучение модели](ml/README.md)

## Тесты

```bash
python -m pip install -r requirements-dev.txt
python -m pytest -q
```
