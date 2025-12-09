# daily_stats_collector.py
import os
from datetime import date

import psycopg2
import requests
from dotenv import load_dotenv
from lxml import html

# 🧩 ТУТ ТИ ЗАПОВНИШ ВСІ 26 КАТЕГОРІЙ
CAT_URLS = {
    "it": "https://www.work.ua/jobs-it/?advs=1",
    "administration": "https://www.work.ua/jobs-administration/?advs=1",
    "construction-architecture": "https://www.work.ua/jobs-construction-architecture/?advs=1",
    "accounting": "https://www.work.ua/jobs-accounting/?advs=1",
    "hotel-restaurant-tourism": "https://www.work.ua/jobs-hotel-restaurant-tourism/?advs=1",
    "design-art": "https://www.work.ua/jobs-design-art/?advs=1",
    "publishing-media": "https://www.work.ua/jobs-publishing-media/?advs=1",
    "beauty-sports": "https://www.work.ua/jobs-beauty-sports/?advs=1",
    "culture-music-showbiz": "https://www.work.ua/jobs-culture-music-showbiz/?advs=1",
    "logistic-supply-chain": "https://www.work.ua/jobs-logistic-supply-chain/?advs=1",
    "marketing-advertising-pr": "https://www.work.ua/jobs-marketing-advertising-pr/?advs=1",
    "healthcare": "https://www.work.ua/jobs-healthcare/?advs=1",
    "real-estate": "https://www.work.ua/jobs-real-estate/?advs=1",
    "education-scientific": "https://www.work.ua/jobs-education-scientific/?advs=1",
    "security": "https://www.work.ua/jobs-security/?advs=1",
    "sales": "https://www.work.ua/jobs-sales/?advs=1",
    "production-engineering": "https://www.work.ua/jobs-production-engineering/?advs=1",
    "retail": "https://www.work.ua/jobs-retail/?advs=1",
    "office-secretarial": "https://www.work.ua/jobs-office-secretarial/?advs=1",
    "agriculture": "https://www.work.ua/jobs-agriculture/?advs=1",
    "insurance": "https://www.work.ua/jobs-insurance/?advs=1",
    "customer-service": "https://www.work.ua/jobs-customer-service/?advs=1",
    "telecommunications": "https://www.work.ua/jobs-telecommunications/?advs=1",
    "management-executive": "https://www.work.ua/jobs-management-executive/?advs=1",
    "auto-transport": "https://www.work.ua/jobs-auto-transport/?advs=1",
    "hr-recruitment": "https://www.work.ua/jobs-hr-recruitment/?advs=1",
    "banking-finance": "https://www.work.ua/jobs-banking-finance/?advs=1",
    "legal": "https://www.work.ua/jobs-legal/?advs=1",
}


def get_db_conn():
    load_dotenv()
    return psycopg2.connect(
        host=os.getenv("DB_HOST"),
        database=os.getenv("DB_NAME"),
        user=os.getenv("DB_USER"),
        password=os.getenv("DB_PASSWORD"),
        port=os.getenv("DB_PORT"),
    )


def get_vacancy_count_for_category(url: str) -> int:
    response = requests.get(url, timeout=10)
    tree = html.fromstring(response.content)
    job_count = tree.xpath(
        "normalize-space(substring-before(//div/span[contains(text(), 'вакансі')]/text(), 'вакансі'))")
    return int(job_count)


def main():
    conn = get_db_conn()
    cur = conn.cursor()

    today = date.today()
    print(f"📅 Збираємо статистику за {today}")

    # 1. Витягуємо всі категорії з БД
    cur.execute("SELECT id, code, name FROM categories ORDER BY id;")
    categories = cur.fetchall()
    print(f"🔢 Знайдено {len(categories)} категорій у таблиці categories")

    for category_id, code, name in categories:
        print(f"\n🔹 Категорія id={category_id}, code='{code}', name='{name}'")

        url = CAT_URLS.get(code)
        if not url:
            print(f"   ⚠ Немає URL для code='{code}' у CATEGORY_URLS, пропускаю.")
            continue

        print(f"   URL: {url}")

        try:
            cnt = get_vacancy_count_for_category(url)
        except Exception as e:
            print(f"   ❌ Помилка при парсингу: {e}")
            continue

        print(f"   Знайдено вакансій: {cnt}")

        # 2. Запис/оновлення в daily_category_stats
        cur.execute(
            """
            INSERT INTO daily_category_stats (category_id, stat_date, vacancies_cnt)
            VALUES (%s, %s, %s)
            ON CONFLICT (category_id, stat_date)
            DO UPDATE SET vacancies_cnt = EXCLUDED.vacancies_cnt;
            """,
            (category_id, today, cnt),
        )

    conn.commit()
    cur.close()
    conn.close()
    print("\n✅ Готово: дані записані в daily_category_stats")


if __name__ == "__main__":
    main()
