import os
from datetime import datetime, date

import psycopg2
import pandas as pd
from dotenv import load_dotenv
from prophet import Prophet


# Скільки днів вперед прогнозуємо
MAX_HORIZON_DAYS = 180  # можна поставити 365, але 180 менш дике екстраполювання

# Мінімальна кількість днів історії, щоб вважати модель більш-менш адекватною
MIN_HISTORY_DAYS = 30


def get_db_conn():
    load_dotenv()
    return psycopg2.connect(
        host=os.getenv("DB_HOST"),
        database=os.getenv("DB_NAME"),
        user=os.getenv("DB_USER"),
        password=os.getenv("DB_PASSWORD"),
        port=os.getenv("DB_PORT"),
    )


def fetch_categories(conn) -> pd.DataFrame:
    return pd.read_sql(
        "SELECT id, code, name FROM categories ORDER BY id;",
        conn,
    )


def fetch_history(conn, category_id: int) -> pd.DataFrame:
    return pd.read_sql(
        """
        SELECT stat_date, vacancies_cnt
        FROM daily_category_stats
        WHERE category_id = %s
        ORDER BY stat_date;
        """,
        conn,
        params=(category_id,),
    )


def save_forecast(conn, category_id: int, run_at: datetime, rows):
    """
    rows: список кортежів
    (category_id, run_at, target_date, yhat, yhat_lower, yhat_upper, horizon_days)
    """
    cur = conn.cursor()

    # тримаємо тільки останній прогноз для категорії
    cur.execute(
        "DELETE FROM category_forecast_points WHERE category_id = %s;",
        (category_id,),
    )

    insert_query = """
        INSERT INTO category_forecast_points
            (category_id, run_at, target_date, yhat, yhat_lower, yhat_upper, horizon_days)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (category_id, run_at, target_date) DO NOTHING;
    """

    cur.executemany(insert_query, rows)
    conn.commit()
    cur.close()


def compute_bounds(df_prophet: pd.DataFrame):
    """
    Обчислюємо адекватний діапазон вакансій для цієї категорії:
    - нижня межа (мінімально допустима кількість вакансій у прогнозі),
    - верхня межа (максимально допустима).

    Логіка:
    - беремо max, median та останнє значення;
    - "типовий рівень" беремо як max(median, last_y);
    - мінімум дозволяємо просісти максимум у ~5 разів від типового рівня;
    - максимум обмежуємо ~1.5–2x від максимуму історії.
    """

    max_y = float(df_prophet["y"].max())
    median_y = float(df_prophet["y"].median())
    last_y = float(df_prophet["y"].iloc[-1])

    # базовий рівень, від якого відштовхуємось
    base_level = max(median_y, last_y, 1.0)

    # нижня межа: не дозволяємо впасти більше ніж у 5 разів від бази
    min_floor = max(base_level / 5.0, 1.0)

    # верхня межа: не дозволяємо злітати більше ніж х1.5–2 від максимуму історії
    cap = max(
        max_y * 1.5,   # хоч би трохи вище, ніж все, що бачили
        base_level * 1.5,
        10.0,          # страховка, якщо числа дуже маленькі
    )

    return min_floor, cap


def train_and_forecast_for_category(conn, category_id: int, code: str, name: str, run_at: datetime):
    print(f"\n📈 Категорія [{code}] ({name}), id={category_id}")

    df_hist = fetch_history(conn, category_id)
    n = len(df_hist)

    if n == 0:
        print("   ❌ Немає історії, пропускаю.")
        return

    print(f"   Історичних днів: {n}")
    if n < MIN_HISTORY_DAYS:
        print(f"   ⚠ Менше {MIN_HISTORY_DAYS} днів історії – прогноз буде менш надійним.")

    # Готуємо дані для Prophet
    df_prophet = df_hist.rename(columns={"stat_date": "ds", "vacancies_cnt": "y"})
    df_prophet["ds"] = pd.to_datetime(df_prophet["ds"])

    # Межі для цієї категорії
    min_floor, cap = compute_bounds(df_prophet)
    print(f"   🔒 Межі вакансій: min≈{min_floor:.1f}, max≈{cap:.1f}")

    # Для logistic growth Prophet вимагає колонки 'floor' і 'cap', і y між ними
    # Виставляємо floor=0 для тренування (бо історія може бути нижче min_floor),
    # а cap – як розраховано вище.
    df_prophet["floor"] = 0.0
    df_prophet["cap"] = cap

    # Створюємо модель з логістичним трендом і більш плавними змінами
    m = Prophet(
        growth="logistic",
        yearly_seasonality=False,   # поки не маємо повного року історії
        weekly_seasonality=True,
        daily_seasonality=False,
        changepoint_prior_scale=0.05,   # менше -> плавніший тренд
        seasonality_prior_scale=1.0,
    )

    m.fit(df_prophet)

    # Робимо майбутній датафрейм
    future = m.make_future_dataframe(periods=MAX_HORIZON_DAYS, freq="D")
    future["floor"] = 0.0
    future["cap"] = cap

    forecast = m.predict(future)

    last_ds = df_prophet["ds"].max()
    forecast_future = forecast[forecast["ds"] > last_ds].copy()

    if forecast_future.empty:
        print("   ⚠ Немає майбутніх точок у прогнозі, пропускаю.")
        return

    rows = []
    run_date: date = run_at.date()

    for _, row in forecast_future.iterrows():
        target_date = row["ds"].date()
        horizon_days = (target_date - run_date).days

        raw_yhat = float(row["yhat"])
        raw_lower = row.get("yhat_lower", None)
        raw_upper = row.get("yhat_upper", None)

        # 🔧 Основний прогноз: зажимаємо в [min_floor, cap]
        yhat = min(max(raw_yhat, min_floor), cap)

        # Нижня межа: не нижче min_floor, не вище самого прогнозу
        if raw_lower is not None and not pd.isna(raw_lower):
            lower_clamped = min(max(float(raw_lower), min_floor), yhat)
            yhat_lower_val = lower_clamped
        else:
            yhat_lower_val = min_floor

        # Верхня межа: не нижче самого прогнозу, не вище cap
        if raw_upper is not None and not pd.isna(raw_upper):
            upper_clamped = max(min(float(raw_upper), cap), yhat)
            yhat_upper_val = upper_clamped
        else:
            yhat_upper_val = cap

        rows.append(
            (
                category_id,
                run_at,
                target_date,
                yhat,
                yhat_lower_val,
                yhat_upper_val,
                horizon_days,
            )
        )

    save_forecast(conn, category_id, run_at, rows)
    print(f"   ✅ Збережено {len(rows)} прогнозних точок.")


def main():
    conn = get_db_conn()
    categories = fetch_categories(conn)

    if categories.empty:
        print("❌ Таблиця categories порожня.")
        conn.close()
        return

    print(f"🔢 Знайдено {len(categories)} категорій для тренування.")

    run_at = datetime.utcnow()
    print(f"🕒 Запуск тренування, run_at = {run_at.isoformat()}")

    for _, row in categories.iterrows():
        train_and_forecast_for_category(
            conn,
            category_id=row["id"],
            code=row["code"],
            name=row["name"],
            run_at=run_at,
        )

    conn.close()
    print("\n🎯 Завершено тренування та збереження прогнозів.")


if __name__ == "__main__":
    main()
