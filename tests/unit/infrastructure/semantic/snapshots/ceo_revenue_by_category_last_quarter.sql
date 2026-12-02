-- @time_start TIMESTAMP = datetime.datetime(2026, 7, 1, 0, 0, tzinfo=datetime.timezone.utc)
-- @time_end TIMESTAMP = datetime.datetime(2026, 10, 1, 0, 0, tzinfo=datetime.timezone.utc)
SELECT
  products.category AS category,
  SUM(
    IF(NOT order_items.status IN ('Cancelled', 'Returned'), order_items.sale_price, NULL)
  ) AS revenue
FROM `bigquery-public-data.thelook_ecommerce.order_items` AS order_items
LEFT JOIN `bigquery-public-data.thelook_ecommerce.products` AS products
  ON order_items.product_id = products.id
WHERE
  (
    order_items.created_at >= @time_start AND order_items.created_at < @time_end
  )
GROUP BY
  category
ORDER BY
  revenue DESC
LIMIT 100
