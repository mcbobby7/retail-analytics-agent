-- @time_start TIMESTAMP = datetime.datetime(2026, 1, 1, 0, 0, tzinfo=datetime.timezone.utc)
-- @time_end TIMESTAMP = datetime.datetime(2026, 4, 1, 0, 0, tzinfo=datetime.timezone.utc)
SELECT
  DATE_TRUNC(DATE(order_items.created_at), MONTH) AS month,
  SUM(
    IF(NOT order_items.status IN ('Cancelled', 'Returned'), order_items.sale_price, NULL)
  ) AS revenue,
  SAFE_DIVIDE(
    (
      SUM(
        IF(NOT order_items.status IN ('Cancelled', 'Returned'), order_items.sale_price, NULL)
      )
    ),
    (
      COUNT(DISTINCT IF(order_items.status <> 'Cancelled', order_items.order_id, NULL))
    )
  ) AS avg_order_value
FROM `bigquery-public-data.thelook_ecommerce.order_items` AS order_items
WHERE
  (
    order_items.created_at >= @time_start AND order_items.created_at < @time_end
  )
GROUP BY
  month
ORDER BY
  month ASC
LIMIT 100
