"""Idempotent seed loader preserving original dataset IDs verbatim."""

from __future__ import annotations

import json
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.models import Dish, Restaurant
from app.db.session import SessionLocal


def seed_database(session: Session, dataset_dir: Path | None = None) -> tuple[int, int]:
    """Upsert restaurants and dishes from JSON files without mutating values."""
    base_dir = Path(dataset_dir or settings.dataset_dir)
    restaurants_path = base_dir / "restaurants.json"
    dishes_path = base_dir / "dishes.json"

    restaurants_raw = json.loads(restaurants_path.read_text(encoding="utf-8"))
    dishes_raw = json.loads(dishes_path.read_text(encoding="utf-8"))

    for row in restaurants_raw:
        session.merge(
            Restaurant(
                id=row["id"],
                name=row["name"],
                city=row["city"],
                cuisine=row["cuisine"],
                description=row.get("description", ""),
                lat=float(row["lat"]),
                lng=float(row["lng"]),
                rating=float(row["rating"]),
                open_hours=row["open_hours"],
                is_open=bool(row["is_open"]),
                price_band=int(row["price_band"]),
            )
        )
    session.flush()

    for row in dishes_raw:
        session.merge(
            Dish(
                id=row["id"],
                restaurant_id=row["restaurant_id"],
                name=row["name"],
                veg_type=row["veg_type"],
                jain_friendly=bool(row["jain_friendly"]),
                spice_level=int(row["spice_level"]),
                allergens=list(row.get("allergens") or []),
                price=int(row["price"]),
                prep_minutes=int(row["prep_minutes"]),
                rating=float(row["rating"]),
            )
        )
    session.commit()

    restaurant_count = session.scalar(select(func.count(Restaurant.id))) or 0
    dish_count = session.scalar(select(func.count(Dish.id))) or 0
    return int(restaurant_count), int(dish_count)


def main() -> None:
    with SessionLocal() as session:
        rest_count, dish_count = seed_database(session)
        print(f"Seeded {rest_count} restaurants and {dish_count} dishes.")


if __name__ == "__main__":
    main()
