SELECT
  order_items.user_id AS user_id,
  SUM(
    IF(NOT order_items.status IN ('Cancelled', 'Returned'), order_items.sale_price, NULL)
  ) AS revenue,
  COUNT(DISTINCT IF(order_items.status <> 'Cancelled', order_items.order_id, NULL)) AS orders_count
FROM `bigquery-public-data.thelook_ecommerce.order_items` AS order_items
GROUP BY
  user_id
ORDER BY
  revenue DESC
LIMIT 10
