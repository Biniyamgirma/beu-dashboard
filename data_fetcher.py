import os
import time
import tempfile
import logging
import pandas as pd
from sqlalchemy import inspect, text
from db_connection import create_db_engine
import numpy as np
import datetime as dt

CSV_PATH = os.path.join(os.path.dirname(__file__), 'delivered_data.csv')
SALES_CSV_PATH = os.path.join(os.path.dirname(__file__), 'sales_data.csv')
CANCELLATIONS_CSV_PATH = os.path.join(os.path.dirname(__file__), 'cancellations_data.csv')


def _supports_item_columns() -> bool:
    engine = create_db_engine()
    inspector = inspect(engine)
    tables = inspector.get_table_names()
    return "order_items" in tables and "menu_items" in tables


def fetch_data_all_sales(start_date: str | None = None,end_date: str | None = None):
    if start_date is None and end_date is None:
        start_date = (pd.Timestamp.now().normalize() - pd.DateOffset(months=2)).strftime('%Y-%m-%d %H:%M:%S')
        end_date = pd.Timestamp.now().strftime('%Y-%m-%d %H:%M:%S')
    else:
        start_date = pd.to_datetime(start_date).normalize().strftime('%Y-%m-%d %H:%M:%S')
        end_date = pd.to_datetime(end_date).normalize().strftime('%Y-%m-%d %H:%M:%S')

    query = text("""
        SELECT
          orders.id AS ORDERS,
          orders.created_at,
          restaurants.name AS `Restaurant name`,
          JSON_Extract(order_details.food_details, "$.name") AS product,
          order_details.price,
          order_details.quantity,
          orders.order_status,
          categories.name AS category,
          CASE
            WHEN admins.f_name IN (
                'Yohannes',
                'Abel',
                'Chernet',
                'Dawit'
              ) THEN 'Team 1'
            WHEN admins.f_name IN (
                'Mifta',
                'Sofonias',
                'Rekik',
                'Haregewyn'
              ) THEN 'Team 2'
            ELSE 'NO TEAM'
          END AS Team,
          CONCAT(admins.f_name, ' ', admins.l_name) AS bd_name
        FROM
          orders
          JOIN restaurants ON restaurants.id = orders.restaurant_id
          LEFT JOIN restaurant_fee_details fee ON fee.order_id = orders.id
          LEFT JOIN order_details ON order_details.order_id = orders.id
          LEFT JOIN categories ON categories.id = restaurants.category_id
          LEFT JOIN admins ON admins.id = restaurants.business_developer_id
        WHERE
          (
            orders.order_status = 'delivered'
            OR (
              orders.order_status = 'canceled'
              AND (
                orders.cancelation_reason IN ('R41', 'R42', 'R28')
                OR orders.cancelation_reason LIKE 'I%%'
              )
            )
          )
          AND orders.created_at >= :start_date
          AND orders.created_at < :end_date
          AND restaurants.id NOT IN (999, 1329)
          AND restaurants.name NOT LIKE 'Ethio-post%%'
        GROUP BY
          order_details.id
        ORDER BY
          orders.created_at ASC;
    """)

    with create_db_engine().connect() as connection:
      chunks = pd.read_sql(query, connection, params={"start_date": start_date, "end_date": end_date}, chunksize=50000)
      result = pd.concat(chunks, ignore_index=True) if chunks is not None else pd.DataFrame()

    if not result.empty:
      _safe_write_csv(result, SALES_CSV_PATH)

    return result


def fetch_data_all_cancellations(start_date: str | None = None, end_date: str | None = None):
    # Use full datetimes (current date + time) so we include up-to-the-second records.
    if end_date is None:
        end_date = pd.Timestamp.now()
    else:
        end_date = pd.to_datetime(end_date)

    if start_date is None:
        start_date = end_date - pd.DateOffset(months=2)
    else:
        start_date = pd.to_datetime(start_date)

    # Fixed Indentation here
    query = text("""
        SELECT
          orders.id,
          DATE_FORMAT(orders.created_at, '%Y-%m-%d %H:%i:%s') AS created_at,
          res.name AS restaurant_name,
          JSON_UNQUOTE(JSON_EXTRACT(or_detail.food_details, "$.name")) AS product,
          or_detail.price AS unit_price,
          or_detail.quantity,
          orders.delivery_charge,
          orders.order_amount,
          can_reason.message AS cancellation_reason,
          orders.order_status,
          CONCAT(admins.f_name, ' ', admins.l_name) AS BD,
          CASE
              WHEN admins.f_name IN (
                'Yohannes',
                'Abel',
                'Chernet',
                'Dawit'
              ) THEN 'Team 1'
            WHEN admins.f_name IN (
                'Mifta',
                'Sofonias',
                'Rekik',
                'Haregewyn'
              ) THEN 'Team 2'
              ELSE 'NO TEAM'
            END AS Team,
          (TIMESTAMPDIFF(SECOND, orders.placed_at, orders.canceled) / 60) AS cancel_time,
          categories.name AS category
        FROM
          orders
          JOIN restaurants res ON res.id = orders.restaurant_id
          JOIN order_details or_detail ON or_detail.order_id = orders.id
          LEFT JOIN cancellation_reasons can_reason ON can_reason.id = orders.cancelation_reason
          LEFT JOIN categories ON categories.id = res.category_id            -- Changed to LEFT JOIN
          LEFT JOIN admins ON admins.id = res.business_developer_id          -- Changed to LEFT JOIN
          LEFT JOIN food ON or_detail.food_id = food.id
        WHERE
          orders.created_at BETWEEN :start_date AND :end_date
          AND orders.order_status = 'canceled'
          AND orders.restaurant_id NOT IN (999, 1329)
          -- REMOVED the strict cancellation reason filter to fetch ALL canceled orders
          AND (
           can_reason.message LIKE '(Restaurant)%'
            OR orders.cancelation_reason IN ('C5', 'C2', 'C7', 'C8', 'R15')
         )
        GROUP BY
          or_detail.id
        ORDER BY
          orders.id ASC;
    """)

    with create_db_engine().connect() as connection:
        chunks = pd.read_sql(
            query,
            connection,
            params={
                "start_date": start_date.strftime('%Y-%m-%d %H:%M:%S'),
                "end_date": end_date.strftime('%Y-%m-%d %H:%M:%S'),
            },
            chunksize=50000,
        )
        # Handle generator output from chunksize safely
        result = pd.concat(chunks, ignore_index=True) if chunks else pd.DataFrame()

    if not result.empty:
        _safe_write_csv(result, CANCELLATIONS_CSV_PATH)

    return result


def fetch_data_all_delivered(start_date: str | None = None, end_date: str | None = None):
    # Use full datetimes (current date + time) so delivered fetches include up-to-now records.
    if end_date is None:
        end_date = pd.Timestamp.now()
    else:
        end_date = pd.to_datetime(end_date)

    if start_date is None:
      start_date = end_date - pd.DateOffset(months=2)
    else:
      start_date = pd.to_datetime(start_date)

    if _supports_item_columns():
        query = text("""
            SELECT
              orders.id AS ORDERS,
              restaurants.name AS `Restaurant name`,
              DATE_FORMAT(orders.created_at, '%Y-%m-%d %H:%i:%s') AS created_at,
                    IF(
                      order_status = 'delivered',
                      IF(
                        orders.coupon_discount_amount = 0 AND coupon_code IS NOT NULL,
                        orders.original_delivery_charge,
                        orders.coupon_discount_amount
                      ),
                      0
                    )
                   AS coupon_discount,
              restaurant_fee_details.restaurant_discount,
              restaurant_fee_details.restaurant_discount_on_food,
              restaurant_fee_details.beu_discount,
              restaurant_fee_details.beu_discount_on_food,
              restaurant_fee_details.restaurant_fee,
              restaurant_fee_details.commission_value,
              IF(categories.name IS NOT NULL, categories.name, 'null') AS Categories_Name,
              CONCAT(admins.f_name, ' ', admins.l_name) AS `BD NAME`,
              CASE
                WHEN admins.f_name IN (
                'Yohannes',
                'Abel',
                'Chernet',
                'Dawit'
              ) THEN 'Team 1'
            WHEN admins.f_name IN (
                'Mifta',
                'Sofonias',
                'Rekik',
                'Haregewyn'
              ) THEN 'Team 2'
                ELSE 'NO TEAM'
              END AS Team,
              COALESCE(GROUP_CONCAT(DISTINCT menu_items.name ORDER BY menu_items.name SEPARATOR ', '), '') AS item_names
            FROM
              orders
              JOIN restaurants ON restaurants.id = orders.restaurant_id
              JOIN restaurant_fee_details ON restaurant_fee_details.order_id = orders.id
              LEFT JOIN categories ON restaurants.category_id = categories.id
              JOIN admins ON admins.id = restaurants.business_developer_id
              LEFT JOIN order_items ON order_items.order_id = orders.id
              LEFT JOIN menu_items ON menu_items.id = order_items.menu_item_id
            WHERE
              orders.created_at BETWEEN :start_date AND :end_date
              AND restaurants.name NOT LIKE 'Ethio-post%'
              AND restaurants.id NOT IN (999, 1329)
              AND orders.order_status = 'delivered'
            GROUP BY
              orders.id,
              restaurants.name,
              orders.created_at,
              orders.coupon_discount_amount,
              restaurant_fee_details.restaurant_discount,
              restaurant_fee_details.restaurant_discount_on_food,
              restaurant_fee_details.beu_discount,
              restaurant_fee_details.beu_discount_on_food,
              restaurant_fee_details.restaurant_fee,
              restaurant_fee_details.commission_value,
              categories.name,
              admins.f_name,
              admins.l_name
            ORDER BY orders.created_at ASC;
        """)
    else:
        query = text("""
            SELECT
              orders.id AS ORDERS,
              restaurants.name AS `Restaurant name`,
              DATE_FORMAT(orders.created_at, '%Y-%m-%d %H:%i:%s') AS created_at,
              orders.coupon_discount_amount,
              restaurant_fee_details.restaurant_discount,
              restaurant_fee_details.restaurant_discount_on_food,
              restaurant_fee_details.beu_discount,
              restaurant_fee_details.beu_discount_on_food,
              restaurant_fee_details.restaurant_fee,
              restaurant_fee_details.commission_value,
              IF(categories.name IS NOT NULL, categories.name, 'null') AS Categories_Name,
              CONCAT(admins.f_name, ' ', admins.l_name) AS `BD NAME`,
              CASE
                WHEN admins.f_name IN (
                'Yohannes',
                'Abel',
                'Chernet',
                'Dawit'
              ) THEN 'Team 1'
            WHEN admins.f_name IN (
                'Mifta',
                'Sofonias',
                'Rekik',
                'Haregewyn'
              ) THEN 'Team 2'
              END AS Team,
              '' AS item_names
            FROM
              orders
              JOIN restaurants ON restaurants.id = orders.restaurant_id
              JOIN restaurant_fee_details ON restaurant_fee_details.order_id = orders.id
              LEFT JOIN categories ON restaurants.category_id = categories.id
              JOIN admins ON admins.id = restaurants.business_developer_id
            WHERE
              DATE(orders.created_at) BETWEEN :start_date AND :end_date
              AND restaurants.name NOT LIKE 'Ethio-post%'
              AND restaurants.id NOT IN (999, 1329)
              AND orders.order_status = 'delivered'
            ORDER BY orders.created_at ASC;
        """)

    with create_db_engine().connect() as connection:
      chunks = pd.read_sql(
        query,
        connection,
        params={
          "start_date": start_date.strftime('%Y-%m-%d %H:%M:%S'),
          "end_date": end_date.strftime('%Y-%m-%d %H:%M:%S'),
        },
        chunksize=50000,
      )
      result = pd.concat(chunks, ignore_index=True) if chunks is not None else pd.DataFrame()

    if not result.empty:
      _safe_write_csv(result, CSV_PATH)

    return result

def fetch_marketing_budgets(start_date: str | None = None, end_date: str | None = None):


    # Use full datetimes (current date + time) so we include up-to-the-second records.
    if end_date is None:
      end_date = pd.Timestamp.now()
    else:
      end_date = pd.to_datetime(end_date)

    if start_date is None:
      start_date = end_date - pd.DateOffset(months=2)
    else:
      start_date = pd.to_datetime(start_date)

      query = text("""
                  SELECT
              CONCAT(MIN(DATE(orders.created_at)), " - ", MAX(DATE(orders.created_at))) AS date_range,
              SUM(
                IF(
                  order_status = 'delivered',
                  IF(
                    orders.coupon_discount_amount = 0 AND coupon_code IS NOT NULL,
                    orders.original_delivery_charge,
                    orders.coupon_discount_amount
                  ),
                  0
                )
              ) AS coupon_discount,

              -- 2. Standard Aggregations
              sum(rfd.beu_discount
                  + rfd.beu_discount_on_food) as beu_discount,
              SUM(IF(wt.transaction_type LIKE '%debit%', wt.debit, 0)) AS wallet_used,
              SUM(orders.streak_discount_amount) AS streak_discount,
              SUM(orders.tier_discount_amount) AS tier_discount,
              -- 3. POS Discount
              SUM(IF(orders.created_by =372, orders.pos_discount_amount, 0)) AS pos_discount,

              -- 4. Fixed JSON Delivery Charge logic (Added unique aliases and commas)
              SUM(IF(orders.log_details ->> '$.delivery_charges.free_delivery' = '1', orders.original_delivery_charge, 0)) AS free_delivery_Res,
              SUM(IF(orders.log_details ->> '$.delivery_charges.free_delivery' = '2', orders.original_delivery_charge, 0)) AS free_delivery_Coupoun,
              -- SUM(IF(orders.log_details ->> '$.delivery_charges.free_delivery' = '3', orders.original_delivery_charge, 0)) AS free_delivery_Driver,
              -- SUM(IF(orders.log_details ->> '$.delivery_charges.free_delivery' = '4', orders.original_delivery_charge, 0)) AS free_delivery_Refferal,
              SUM(IF(orders.log_details ->> '$.delivery_charges.free_delivery' = '5', orders.original_delivery_charge, 0)) AS free_delivery_tier,
              SUM(IF(orders.log_details ->> '$.delivery_charges.free_delivery' = '6', orders.original_delivery_charge, 0)) AS free_delivery_streak
              -- SUM(IF(orders.log_details ->> '$.delivery_charges.free_delivery' = '7', orders.original_delivery_charge, 0)) AS free_delivery_order_takeaway,
              -- SUM(IF(orders.log_details ->> '$.delivery_charges.free_delivery' = '8', orders.original_delivery_charge, 0)) AS free_delivery_Pos

            FROM orders
            JOIN restaurant_fee_details rfd ON rfd.order_id = orders.id
            LEFT JOIN wallet_transactions wt ON wt.order_id = orders.id
            WHERE DATE(orders.created_at) BETWEEN :start_date AND :end_date
              and orders.order_status = "delivered";
                """)

      with create_db_engine().connect() as connection:
        df = pd.read_sql(
            query,
            connection,
            params={
                "start_date": start_date.strftime('%Y-%m-%d %H:%M:%S'),
                "end_date": end_date.strftime('%Y-%m-%d %H:%M:%S'),
            }
        )
        return df

def _safe_write_csv(df: pd.DataFrame, path: str) -> str:
    """Write CSV safely: atomic replace via temp file, fallback to timestamped file on PermissionError.

    Returns the path written to (may be original path or fallback path).
    """
    logging.basicConfig()
    dirpath = os.path.dirname(path) or "."
    try:
      # create temp file in same dir to allow atomic replace across filesystems
      with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", delete=False, dir=dirpath, suffix=".csv", newline="") as tmp:
        tmp_name = tmp.name
        df.to_csv(tmp_name, index=False, encoding="utf-8")
      # attempt atomic replace
      try:
        os.replace(tmp_name, path)
        return path
      except PermissionError:
        # target locked; fallback
        ts_path = f"{path}.csv"
        try:
          os.replace(tmp_name, ts_path)
          logging.warning(f"Could not replace {path}; wrote fallback {ts_path}")
          return ts_path
        except Exception as e:  # final fallback: write directly without replace
          logging.warning(f"Fallback replace failed: {e}; attempting direct write to {ts_path}")
          df.to_csv(ts_path, index=False, encoding="utf-8")
          return ts_path
    except PermissionError as e:
      # can't write temp file in dir (OneDrive lock or permissions) — write to temp dir instead
      tmpdir = tempfile.gettempdir()
      ts_path = os.path.join(tmpdir, f"{os.path.basename(path)}.{int(time.time())}.csv")
      df.to_csv(ts_path, index=False, encoding="utf-8")
      logging.warning(f"PermissionError writing to {path}; wrote to {ts_path} instead: {e}")
      return ts_path
    except Exception as e:
      logging.error(f"Unexpected error writing CSV to {path}: {e}")
      raise

def fetch_All_delivered(start_date: str | None = None, end_date: str | None = None):
    query = """
                    SELECT
                        orders.id, res.name as 'restaurant name', orders.created_at, orders.order_amount,
                        orders.coupon_discount_amount, orders.restaurant_discount_amount, orders.delivery_charge,
                        rfd.total_price, rfd.quantity, rfd.restaurant_discount, rfd.restaurant_discount_on_food,
                        rfd.beu_discount, rfd.beu_discount_on_food, rfd.price_after_restaurant_discount,
                        rfd.restaurant_fee, rfd.commission_value, ca.name as `resturant category`,
                        orders.order_status, orders.cancelation_reason, orders.service_charge,
                        orders.log_details->>'$.service_charges.restaurant_service_charge_amount' as resturant_service_charge,
                        res.comission, users.id AS user_id, users.app_language, users.phone, u_dz.name as user_district,
                        orders.created_by, orders.language_pref_fee,
                        orders.delivery_address ->> '$.dz_name' AS customer_district,
                        orders.delivery_address ->> '$.address' AS customer_addresses,
                        dz.name AS restaurant_district, CONCAT(admins.f_name, ' ', admins.l_name) AS `BD NAME`,
                        CASE
                            WHEN admins.f_name IN (
                                'Yohannes',
                                'Abel',
                                'Chernet',
                                'Dawit'
                              ) THEN 'Team 1'
                            WHEN admins.f_name IN (
                                'Mifta',
                                'Sofonias',
                                'Rekik',
                                'Haregewyn'
                              ) THEN 'Team 2'
                            ELSE 'NO TEAM'
                        END AS Team
                    FROM orders
                    JOIN users ON users.id = orders.user_id
                    JOIN restaurants res ON res.id = orders.restaurant_id
                    LEFT JOIN categories ca ON ca.id = res.category_id
                    JOIN restaurant_fee_details rfd ON rfd.order_id = orders.id
                    JOIN delivery_zones dz ON dz.id = res.z_id
                    JOIN delivery_zones u_dz ON u_dz.id=users.z_id
                    JOIN admins ON admins.id = res.business_developer_id
                    WHERE DATE(orders.created_at) BETWEEN %s AND %s
                    AND orders.order_status = 'delivered';
                    """
    with create_db_engine().connect() as connection:
        chunks = pd.read_sql(query, connection, params=(start_date, end_date), chunksize=50000)
        result = pd.concat(chunks, ignore_index=True) if chunks is not None else pd.DataFrame()
        return result

def fetch_All_Canclation(start_date: str | None = None, end_date: str | None = None):
    query = """
                SELECT
                    orders.id, res.name as `Rest_Name`, orders.created_at, orders.order_amount,
                    orders.coupon_discount_amount, orders.restaurant_discount_amount, orders.delivery_charge,
                    rfd.total_price, rfd.quantity, rfd.restaurant_discount, rfd.restaurant_discount_on_food,
                    rfd.beu_discount, rfd.beu_discount_on_food, rfd.price_after_restaurant_discount, rfd.restaurant_fee,
                    orders.log_details->>'$.service_charges.restaurant_service_charge_amount' as resturant_service_charge,
                    rfd.commission_value, orders.order_status, orders.cancelation_reason, ca.message as `cancelation_reasons`,
                    orders.service_charge, res.comission, users.id AS user_id, users.app_language, users.phone,
                    u_dz.name as user_district, orders.created_by, orders.language_pref_fee,
                    orders.delivery_address ->> '$.dz_name' AS customer_district,
                    orders.delivery_address ->> '$.address' AS customer_addresses,
                    dz.name AS restaurant_district, CONCAT(admins.f_name, ' ', admins.l_name) AS `BD NAME`,
                    CASE
                        WHEN admins.f_name IN (
                            'Yohannes',
                            'Abel',
                            'Chernet',
                            'Dawit'
                          ) THEN 'Team 1'
                        WHEN admins.f_name IN (
                            'Mifta',
                            'Sofonias',
                            'Rekik',
                            'Haregewyn'
                          ) THEN 'Team 2'
                        ELSE 'NO TEAM'
                    END AS Team
                FROM orders
                JOIN users ON users.id = orders.user_id
                JOIN restaurants res ON res.id = orders.restaurant_id
                LEFT JOIN cancellation_reasons ca ON ca.id=orders.cancelation_reason
                LEFT JOIN restaurant_fee_details rfd ON rfd.order_id = orders.id
                JOIN delivery_zones dz ON dz.id = res.z_id
                JOIN admins ON admins.id = res.business_developer_id
                JOIN delivery_zones u_dz ON u_dz.id=users.z_id
                WHERE DATE(orders.created_at) BETWEEN %s AND %s
                AND orders.order_status = 'canceled';
                """
    with create_db_engine().connect() as connection:
        chunks = pd.read_sql(query, connection, params=(start_date, end_date), chunksize=50000)
        result = pd.concat(chunks, ignore_index=True) if chunks is not None else pd.DataFrame()
        return result
def fetch_root_file():
        query = """
                SELECT
                    r.id, r.name as res_name, r.status, r.is_deleted, r.comission, r.service_charge,
                    r.upFrontPayment, r.phone, r.optional_phone_numbers, CAST(r.opening_time AS CHAR) as opening_time, CAST(r.closeing_time AS CHAR) as closeing_time,
                    r.break_start_time, r.break_end_time, r.off_day, r.free_delivery, r.address,
                    categories.name as categorie_name, CONCAT(admins.f_name, ' ', admins.l_name) AS `BD NAME`,
                    CASE
                       WHEN admins.f_name IN (
                            'Yohannes',
                            'Abel',
                            'Chernet',
                            'Dawit'
                          ) THEN 'Team 1'
                        WHEN admins.f_name IN (
                            'Mifta',
                            'Sofonias',
                            'Rekik',
                            'Haregewyn'
                          ) THEN 'Team 2'
                        ELSE 'NO TEAM'
                    END AS Team,
                    dz.name as District,
                    count(distinct if(food.status = 1, food.id, null)) active,
                    count(distinct if(food.status = 0, food.id, null)) inactive
                FROM restaurants r
                LEFT JOIN admins ON admins.id = r.business_developer_id
                LEFT JOIN food ON food.restaurant_id = r.id
                LEFT JOIN delivery_zones dz ON dz.id = r.z_id
                LEFT JOIN categories ON categories.id = r.category_id
                WHERE r.is_deleted != 1
                AND r.name not like 'Ethio-post%%'
                AND food.deleted_at IS NULL
                GROUP BY r.id;
                """
        with create_db_engine().connect() as connection:
            chunks = pd.read_sql(query, connection, chunksize=50000)
            result = pd.concat(chunks, ignore_index=True) if chunks is not None else pd.DataFrame()
        return result
def fetch_restaurant_payment(start_date: str | None = None, end_date: str | None = None):
    query = """
               select od.id                                                                                     as order_details_id,
       o.id                                                                                      as order_id,
       date(o.placed_at)                                                                                as order_date,
       o.created_at                                                                                as created_at,
       f.name                                                                                    as item_name,
       r.name                                                                                    as restaurant_name,
       o.order_status,
       categories.name                                                                            as category,
       CONCAT(admins.f_name, ' ', admins.l_name)                                                   as bd_name,
       CASE
           WHEN admins.f_name IN ('Yohannes', 'Abel', 'Chernet', 'Dawit') THEN 'Team 1'
           WHEN admins.f_name IN ('Mifta', 'Sofonias', 'Rekik', 'Haregewyn') THEN 'Team 2'
           ELSE 'NO TEAM'
       END                                                                                        as Team,
       od.price,
       od.total_add_on_price,
       od.quantity,
       ((od.price * od.quantity)+od.total_add_on_price) as total_amount,
       (
    ((od.price * od.quantity) + od.total_add_on_price)
    - (((od.price * od.quantity) * od.rest_rest_discount) / 100)
    - CASE
        WHEN od.food_discount_type = 'amount' THEN od.food_rest_discount * od.quantity
        ELSE (((od.price * od.quantity) * od.food_rest_discount) / 100)
      END
) AS price_after_res_discount,
   (  (((od.price * od.quantity) * od.rest_rest_discount) / 100)
    + CASE
        WHEN od.food_discount_type = 'amount' THEN od.food_rest_discount * od.quantity
        ELSE (((od.price * od.quantity) * od.food_rest_discount) / 100)
      END) as restaurant_discount,

   (
  (
    (
  (
    ((od.price * od.quantity) + od.total_add_on_price)
    - (((od.price * od.quantity) * od.rest_rest_discount) / 100)
    - CASE
        WHEN od.food_discount_type = 'amount' THEN od.food_rest_discount * od.quantity
        ELSE (((od.price * od.quantity) * od.food_rest_discount) / 100)
      END
)
  ) * rfd.commission_percentage
) / 100) AS commission_amount,
       (
  (
    ((od.price * od.quantity) + od.total_add_on_price)
    - (((od.price * od.quantity) * od.rest_rest_discount) / 100)
    - CASE
        WHEN od.food_discount_type = 'amount' THEN od.food_rest_discount * od.quantity
        ELSE (((od.price * od.quantity) * od.food_rest_discount) / 100)
      END
) - (
  (
    (
      (
        ((od.price * od.quantity) + od.total_add_on_price) - (
          ((od.price * od.quantity) * od.rest_rest_discount) / 100
        ) - CASE
          WHEN od.food_discount_type = 'amount' THEN od.food_rest_discount * od.quantity
          ELSE (
            ((od.price * od.quantity) * od.food_rest_discount) / 100
          )
        END
      )
    ) * rfd.commission_percentage
  ) / 100
)
) AS restaurant_fee
from orders o
         join beu.order_details od on o.id = od.order_id
         join food f on od.food_id = f.id
         join beu.restaurants r on o.restaurant_id = r.id
         join restaurant_fee_details rfd on o.id = rfd.order_id
         left join categories on categories.id = r.category_id
         left join admins on admins.id = r.business_developer_id
where r.id not in (999, 1329)
  and r.name not like 'Ethio-post%%'
  and r.name not like '%%Donate%%'
  and date(o.created_at) between %s and %s

 
  and (
    o.order_status = 'delivered'
        or (
        o.order_status = 'canceled' and (
            o.cancelation_reason in ('R41', 'R42', 'R28')
                or o.cancelation_reason like 'I%%')
        )
    )
                """
    with create_db_engine().connect() as connection:
        chunks = pd.read_sql(query, connection,params=(start_date, end_date), chunksize=50000)
        result = pd.concat(chunks, ignore_index=True) if chunks is not None else pd.DataFrame()
        if "created_at" not in result.columns:
            if "order_date" not in result.columns:
                raise RuntimeError(
                    "fetch_restaurant_payment returned neither 'created_at' nor 'order_date'."
                )
            result["created_at"] = result["order_date"]
        return result
def fetch_restaurant_order_count_in_each_district(start_date: str | None = None, end_date: str | None = None):
    query = """
             select
    date(o.created_at) as order_date,
    r.name as restaurant_name,
        dz.name as district,
        concat(a.f_name,' ',a.l_name) as `Bd name`,
        count(distinct o.id) as order_count


    from orders o
join beu.restaurants r on o.restaurant_id = r.id
join delivery_zones dz on dz.id=r.z_id
join beu.admins a on r.business_developer_id = a.id
        where
date(o.created_at) between %s and %s
  and r.id not in (999, 1329)
and (
    o.order_status = 'delivered'
    or (
      o.order_status = 'canceled' and (
      o.cancelation_reason in ('R41', 'R42', 'R28')
      or o.cancelation_reason like 'I%%')
    )
  )
group by o.restaurant_id,date(o.created_at);
                """
    with create_db_engine().connect() as connection:
        chunks = pd.read_sql(query, connection,params=(start_date, end_date), chunksize=50000)
        result = pd.concat(chunks, ignore_index=True) if chunks is not None else pd.DataFrame()
        return result
        
def fetch_low_order_restaurants(first_month_start_date: str | None = None,first_month_end_date: str | None = None,second_month_start_date: str | None = None,second_month_end_date: str | None = None,first_month_start_date_: str | None = None,second_month_end_date_: str | None = None, below_order_count: int | None = 50):
    
    
    # 1. Generate column names
    col_name_1 = dt.datetime.strptime(first_month_start_date, '%Y-%m-%d').strftime('%b_%d') + '_' + dt.datetime.strptime(first_month_end_date, '%Y-%m-%d').strftime('%b_%d')
    col_name_2 = dt.datetime.strptime(second_month_start_date, '%Y-%m-%d').strftime('%b_%d') + '_' + dt.datetime.strptime(second_month_end_date, '%Y-%m-%d').strftime('%b_%d')

    # 2. Use an f-string (f"") to inject the dynamic column names.
    # 3. Use SQLAlchemy named parameters (e.g., :f_start) instead of %s.
    # NOTE: Replace 'o.created_at' if your timestamp column is named differently!
    query = text(f"""
        WITH total_orders AS (
            SELECT
                res.name AS restaurant_name,
                CONCAT(ad.f_name, ' ', ad.l_name) AS `BD_Name`,
                COUNT(DISTINCT IF(o.created_at BETWEEN :f_start AND :f_end, o.id, NULL)) AS `{col_name_1}`,
                COUNT(DISTINCT IF(o.created_at BETWEEN :s_start AND :s_end, o.id, NULL)) AS `{col_name_2}`,
                res.status,
                res.is_deleted
            FROM orders o
            JOIN restaurants res ON res.id = o.restaurant_id
            JOIN admins ad ON ad.id = res.business_developer_id
            WHERE o.created_at BETWEEN :global_start AND :global_end
              AND o.order_status = 'delivered'
            GROUP BY res.name, o.restaurant_id, `BD_Name`, res.status, res.is_deleted
        )
        SELECT *
        FROM total_orders
        WHERE `{col_name_1}` < :below_count
    """)

    # 4. Pass parameters as a dictionary
    params_dict = {
        "f_start": first_month_start_date,
        "f_end": first_month_end_date,
        "s_start": second_month_start_date,
        "s_end": second_month_end_date,
        "global_start": first_month_start_date_,
        "global_end": second_month_end_date_,
        "below_count": below_order_count
    }

    with create_db_engine().connect() as connection:
        # Pass the dictionary to the params argument
        chunks = pd.read_sql(query, connection, params=params_dict, chunksize=50000)
        
        # Concat the chunks generator into a single DataFrame
        result = pd.concat(chunks, ignore_index=True)
        return result
    
def fetch_restaurant_rating(start_date: str | None = None, end_date: str | None = None):
    query = """
             with rastaurant_rating AS (SELECT
  res.id as id,
  res.name,
  count(if(r.rating=1,r.id,null)) AS `1 rating`,
  count(if(r.rating=2,r.id,null)) AS `2 rating`,
  count(if(r.rating=3,r.id,null)) AS `3 rating`,
  count(if(r.rating=4,r.id,null)) AS `4 rating`,
  count(if(r.rating=5,r.id,null)) AS `5 rating`,
  avg(r.rating) as average_rating,
  res.status
FROM reviews r
  join restaurants res on res.id=r.restaurant_id
  join orders o on o.id=r.order_id
where DATE(r.created_at) between %s and %s

  group by res.id,res.name
  order by `5 rating` desc)

select
  rr.*,
  count(distinct o.id) as order_count,
  sum(rfd.restaurant_fee) as restaurant_fee
from orders o
    join beu.restaurant_fee_details rfd on o.id = rfd.order_id
  join rastaurant_rating rr on rr.id=o.restaurant_id
where DATE(o.created_at) between %s and %s

  and o.order_status='delivered'

group by o.restaurant_id
  order by rr.`5 rating` desc
                """
    with create_db_engine().connect() as connection:
        chunks = pd.read_sql(query, connection,params=(start_date, end_date, start_date, end_date,), chunksize=50000)
        result = pd.concat(chunks, ignore_index=True) if chunks is not None else pd.DataFrame()
        return result
    
def fetch_new_restaurant_info(start_date: str | None = None, end_date: str | None = None):
    query = """
        select
        r.id as restaurant_id,
        r.name as restaurant_name,
        count(distinct f.id) as item_count,
        r.status as restaurant_status,
        date(r.created_at) as restaurant_joined_date,
        concat(a.f_name,' ',a.l_name) as BD_name
        from restaurants r
        join beu.food f on r.id = f.restaurant_id
        join beu.admins a on r.business_developer_id = a.id
        where  date(r.created_at) between %s and %s
        and f.deleted_at is null
        group by restaurant_id
                """
    with create_db_engine().connect() as connection:
        chunks = pd.read_sql(query, connection,params=(start_date, end_date), chunksize=50000)
        result = pd.concat(chunks, ignore_index=True) if chunks is not None else pd.DataFrame()
        return result
def get_canceled_orders_data():
   
   query = """
           select
date (o.created_at) as date_,
o.payment_method,
count(distinct o.id) as order_count,
count(distinct if(o.payment_status='refunded',o.id,null)) as refund_count
    from orders o
where o.created_at>=now() - interval 3 month
and o.order_status='canceled' and restaurant_id not in (1329 , 999)
group by date(o.created_at), o.payment_method ;
                   """
   
   with create_db_engine().connect() as connection:
      chunks = pd.read_sql(query, connection, chunksize=50000)
      result = pd.concat(chunks, ignore_index=True) if chunks is not None else pd.DataFrame()
      return result

def get_cancellation_reasons_data( start_date: str | None = None, end_date: str | None = None):
     
     query = """
                          select
            ca.message as cancelation_reason,
            count(distinct o.id) as order_count
            from orders o
                join cancellation_reasons ca on ca.id=o.cancelation_reason
            where date(o.created_at) between %s and %s
            and o.order_status='canceled' and restaurant_id not in (1329 , 999)
            group by date(o.created_at), o.cancelation_reason 
            order by order_count desc;

                       """
     with create_db_engine().connect() as connection:
        chunks = pd.read_sql(query, connection, params=(start_date, end_date), chunksize=50000)
        result = pd.concat(chunks, ignore_index=True) if chunks is not None else pd.DataFrame()
        return result
        
    
def get_failed_orders_data(start_date: str | None = None, end_date: str | None = None):
    query = """
                              WITH DailyUserStats AS (
    SELECT
        DATE(o.created_at) AS date_,
        o.payment_method,
        
        -- 1. Count unique users who had at least one failed order (multiple fails count as 1)
        COUNT(DISTINCT CASE WHEN o.order_status = 'failed' THEN o.user_id END) AS unique_failed_users,
        
        -- 2. Count unique users who had at least one successful order
        COUNT(DISTINCT CASE WHEN o.order_status = 'delivered' THEN o.user_id END) AS unique_successful_users,
        
        -- 3. Total unique users who attempted any order (failed or successful)
        COUNT(DISTINCT o.user_id) AS total_unique_users
        
    FROM orders o
    WHERE DATE(o.created_at) BETWEEN %s AND %s
      AND o.restaurant_id NOT IN (1329, 999)
    GROUP BY 
        DATE(o.created_at), 
        o.payment_method
)
SELECT 
    date_,
    payment_method,
    -- Calculate failure rate percentage (failed users / total users * 100)
    ROUND((unique_failed_users * 100.0) / NULLIF(total_unique_users, 0), 2) AS failure_rate_percentage
FROM DailyUserStats
ORDER BY 
    date_ DESC, 
    payment_method;
    
                           """
    with create_db_engine().connect() as connection:
      chunks = pd.read_sql(query, connection, params=(start_date, end_date), chunksize=50000)
      result = pd.concat(chunks, ignore_index=True) if chunks is not None else pd.DataFrame()
      return result
def fetch_restaurant_payment_data_anomali(start_date: str | None = None, end_date: str | None = None):
    query = """
        with Orders_info AS (
select od.id                                                                                     as order_details_id,
       o.id                                                                                      as order_id,
       f.name                                                                                    as item_name,
       r.name                                                                                    as restaurant_name,
       od.price,
       od.total_add_on_price,
       o.edited,
       o.adjusment,
       od.quantity,
       round(((od.price * od.quantity)+od.total_add_on_price),2) as total_amount,
       od.restaurant_discount,
       round((
    ((od.price * od.quantity) + od.total_add_on_price)
    - (((od.price * od.quantity) * od.rest_rest_discount) / 100)
    - CASE
        WHEN od.food_discount_type = 'amount' THEN od.food_rest_discount * od.quantity
        ELSE (((od.price * od.quantity) * od.food_rest_discount) / 100)
      END
),2) AS price_after_res_discount, #### i need to consider this
   round((  (((od.price * od.quantity) * od.rest_rest_discount) / 100)
    + CASE
        WHEN od.food_discount_type = 'amount' THEN od.food_rest_discount * od.quantity
        ELSE (((od.price * od.quantity) * od.food_rest_discount) / 100)
      END),2) as my_restaurant_discount,
   round((
  (
    (
  (
    ((od.price * od.quantity) + od.total_add_on_price)
    - (((od.price * od.quantity) * od.rest_rest_discount) / 100)
    - CASE
        WHEN od.food_discount_type = 'amount' THEN od.food_rest_discount * od.quantity
        ELSE (((od.price * od.quantity) * od.food_rest_discount) / 100)
      END
)
  ) * rfd.commission_percentage
) / 100),2) AS commission_amount,

       round((
  (
    ((od.price * od.quantity) + od.total_add_on_price)
    - (((od.price * od.quantity) * od.rest_rest_discount) / 100)
    - CASE
        WHEN od.food_discount_type = 'amount' THEN od.food_rest_discount * od.quantity
        ELSE (((od.price * od.quantity) * od.food_rest_discount) / 100)
      END
) - (
  (
    (
      (
        ((od.price * od.quantity) + od.total_add_on_price) - (
          ((od.price * od.quantity) * od.rest_rest_discount) / 100
        ) - CASE
          WHEN od.food_discount_type = 'amount' THEN od.food_rest_discount * od.quantity
          ELSE (
            ((od.price * od.quantity) * od.food_rest_discount) / 100
          )
        END
      )
    ) * rfd.commission_percentage
  ) / 100
)
),2) AS restaurant_fee
from orders o
         join beu.order_details od on o.id = od.order_id
         join food f on od.food_id = f.id
         join beu.restaurants r on o.restaurant_id = r.id
         join restaurant_fee_details rfd on o.id = rfd.order_id
where r.id not in (999, 1329)
  and r.name not like 'Ethio-post%%'
  and r.name not like '%%Donate%%'
  and date(o.created_at) between %s and %s

  and (
    o.order_status = 'delivered'
        or (
        o.order_status = 'canceled' and (
            o.cancelation_reason in ('R41', 'R42', 'R28')
                or o.cancelation_reason like 'I%%')
        )
    )
)

select
    oi.order_id,
    sum(oi.total_amount) as od_item_amount,
    rfd.total_price,
    sum(oi.price_after_res_discount) as od_price_after_res_discount,
    sum(oi.commission_amount) as od_commission,
    sum(oi.restaurant_fee) as od_restaurant_fee,
    rfd.price_after_restaurant_discount,
    rfd.commission_value,
    rfd.restaurant_fee,
    oi.adjusment as order_adjustment,
    round((rfd.restaurant_fee - sum(oi.restaurant_fee)),2) as difference
    from Orders_info oi
    join restaurant_fee_details rfd on rfd.order_id=oi.order_id

group by oi.order_id,rfd.restaurant_fee
having ((od_restaurant_fee - rfd.restaurant_fee) > 1 or (od_restaurant_fee - rfd.restaurant_fee) < -1 );
    """
    with create_db_engine().connect() as connection:
        chunks = pd.read_sql(query, connection, params=(start_date, end_date), chunksize=50000)
        result = pd.concat(chunks, ignore_index=True) if chunks is not None else pd.DataFrame()
        return result
def fetch_data_inconsistencies_data_frame(start_date: str | None = None, end_date: str | None = None):
    query = """
     select
    orders.id,
    orders.created_at,
    orders.canceled,
    orders.handover,
    orders.picked_up,
    orders.order_amount,
    orders.payment_method,
    orders.order_status,
    orders.payment_status,
    ca.message as canclation_reason
    from orders
    join restaurants on orders.restaurant_id = restaurants.id
    left join cancellation_reasons ca on ca.id=orders.cancelation_reason
where
  restaurants.id not in(999, 1329)
  and restaurants.name not like 'Ethio-post%%'
  and restaurants.name not like '%%Donate%%'
  and date(orders.created_at) between %s and %s
  and (
    orders.order_status = 'delivered'
    or (
      orders.order_status = 'canceled' and (
      orders.cancelation_reason in ('R41', 'R42', 'R28')
      or orders.cancelation_reason like 'I%%' )
    )
  ) and (orders.id not in (
      select
          order_id
          from restaurant_fee_details

    ) or orders.id not in (
        select
            order_id
            from order_statistics

    ))
                           """
    with create_db_engine().connect() as connection:
      chunks = pd.read_sql(query, connection, params=(start_date, end_date), chunksize=50000)
      result = pd.concat(chunks, ignore_index=True) if chunks is not None else pd.DataFrame()
      return result

def fetch_double_ordered_orders(start_date: str | None = None, end_date: str | None = None):
    query = """
    select
    orders.id,
    orders.created_at,
    orders.canceled,
    orders.handover,
    orders.picked_up,
    orders.order_amount,
    orders.payment_method,
    orders.order_status,
    orders.payment_status,
    ca.message as canclation_reason
    from orders
    join restaurants on orders.restaurant_id = restaurants.id
    left join cancellation_reasons ca on ca.id=orders.cancelation_reason
where
  restaurants.id not in(999, 1329)
  and restaurants.name not like 'Ethio-post%%'
  and restaurants.name not like '%%Donate%%'
  and date(orders.created_at) between %s and %s
   and timestampdiff(second ,orders.placed_at,orders.confirmed)/60 >300;
                           """
    with create_db_engine().connect() as connection:
      chunks = pd.read_sql(query, connection, params=(start_date, end_date), chunksize=50000)
      result = pd.concat(chunks, ignore_index=True) if chunks is not None else pd.DataFrame()
      return result

def fetch_restaurant_payment_summary(start_date: str | None = None, end_date: str | None = None):
    query = """
    select
  restaurants.id AS restaurant_id,
  orders.id AS order_id,
  concat(admins.f_name, ' ', admins.l_name) bd_name,
  restaurants.name,
  orders.created_at,
  orders.order_amount,
  orders.coupon_discount_amount,
  orders.pos_discount_amount,
  orders.restaurant_discount_amount,
  orders.delivery_charge,
  fee.order_id AS fee_order_id,
  fee.total_price,
  fee.restaurant_discount,
  fee.restaurant_discount_on_food,
  fee.beu_discount,
  fee.beu_discount_on_food,
  fee.price_after_restaurant_discount,
  fee.restaurant_fee,
  fee.restaurant_discount_percentage,
  fee.commission_percentage,
  fee.commission_value,
  orders.order_status,
  orders.cancelation_reason
from
  orders
  left join restaurant_fee_details fee on orders.id = fee.order_id
  left join restaurants on restaurants.id = orders.restaurant_id
  left join admins on admins.id = restaurants.business_developer_id
where
  restaurants.id not in(999, 1329)
  and restaurants.name not like 'Ethio-post%%'
  and restaurants.name not like '%%Donate%%'
  and date(orders.created_at) between %s and %s
  and (
    orders.order_status = 'delivered'
    or (
      orders.order_status = 'canceled' and (
      orders.cancelation_reason in ('R41', 'R42', 'R28')
      or orders.cancelation_reason like 'I%%' )
    )
  )

group by orders.id;
                           """
    with create_db_engine().connect() as connection:
      chunks = pd.read_sql(query, connection, params=(start_date, end_date), chunksize=50000)
      result = pd.concat(chunks, ignore_index=True) if chunks is not None else pd.DataFrame()
      return result
def fetch_restaurant_cancellations(start_date: str | None = None, end_date: str | None = None):
    query = """
    select
  message,
  orders.created_at,
  restaurants.id,
  restaurants.name restaurant_name,
  count(orders.id) order_count,
  sum(details.price * details.quantity) total_price,
  round(
    sum(
      (details.price * details.quantity) * restaurants.comission
    ) / 100,
    2
  ) commission,
  orders.cancelation_reason
from
  orders
  join restaurants on restaurants.id = orders.restaurant_id
  join order_details details on details.order_id = orders.id
  join cancellation_reasons cr on cr.id = orders.cancelation_reason
where
  date(orders.created_at) between %s and %s
  and orders.restaurant_id not in(999, 1329)
  and orders.cancelation_reason in ('R18', 'R19','C8','C2','R16','R15')
group by
  restaurants.id
order by
  3 desc;"""
    with create_db_engine().connect() as connection:
      chunks = pd.read_sql(query, connection, params=(start_date, end_date), chunksize=50000)
      result = pd.concat(chunks, ignore_index=True) if chunks is not None else pd.DataFrame()
      return result


def fetch_order_changes_in_details(association_id: str, change_type: int):
    """Fetch detailed operation-log changes for an association and type."""
    query = text("""
        WITH log_keys AS (
            SELECT DISTINCT l.id, k.json_key
            FROM beu.op_logs l
            JOIN JSON_TABLE(
                JSON_MERGE_PRESERVE(JSON_KEYS(l.original), JSON_KEYS(l.updated)),
                '$[*]' COLUMNS (json_key VARCHAR(100) PATH '$')
            ) AS k
            WHERE l.association_id = :association_id
              AND l.type = :change_type
        )
        SELECT
            l.id,
            l.association_id,
            l.created_at,
            CONCAT(a.f_name, ' ', a.l_name) AS admin_name,
            CONCAT(dm.f_name, ' ', dm.l_name) AS driver_name,
            CONCAT(COALESCE(u.f_name, ' '), ' ', COALESCE(u.l_name, ' ')) AS customer_name,
            lk.json_key AS field,
            JSON_EXTRACT(l.original, CONCAT('$."', lk.json_key, '"')) AS old_value,
            JSON_EXTRACT(l.updated, CONCAT('$."', lk.json_key, '"')) AS new_value,
            CASE
                WHEN JSON_CONTAINS_PATH(l.original, 'one', CONCAT('$."', lk.json_key, '"')) = 0 THEN 'added'
                WHEN JSON_CONTAINS_PATH(l.updated, 'one', CONCAT('$."', lk.json_key, '"')) = 0 THEN 'removed'
                ELSE 'changed'
            END AS change_type
        FROM beu.op_logs l
        LEFT JOIN delivery_men dm ON dm.id = l.dm_id
        LEFT JOIN admins a ON a.id = l.admin_id
        LEFT JOIN users u ON u.id = l.customer_id
        JOIN log_keys lk ON lk.id = l.id
        WHERE NOT (
            JSON_EXTRACT(l.original, CONCAT('$."', lk.json_key, '"'))
            <=>
            JSON_EXTRACT(l.updated, CONCAT('$."', lk.json_key, '"'))
        )
        ORDER BY l.id, lk.json_key
    """)
    with create_db_engine().connect() as connection:
        return pd.read_sql(
            query,
            connection,
            params={"association_id": association_id, "change_type": change_type},
        )