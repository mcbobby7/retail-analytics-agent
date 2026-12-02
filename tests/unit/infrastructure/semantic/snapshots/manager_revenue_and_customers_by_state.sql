-- @scope_brands STRING[] = ("Levi's", 'Wrangler')
-- @min_group_size INT64 = 5
SELECT
  users.state AS state,
  SUM(
    IF(NOT order_items.status IN ('Cancelled', 'Returned'), order_items.sale_price, NULL)
  ) AS revenue,
  COUNT(DISTINCT IF(order_items.status <> 'Cancelled', order_items.user_id, NULL)) AS customers
FROM `bigquery-public-data.thelook_ecommerce.order_items` AS order_items
LEFT JOIN `bigquery-public-data.thelook_ecommerce.products` AS products
  ON order_items.product_id = products.id
LEFT JOIN `bigquery-public-data.thelook_ecommerce.users` AS users
  ON order_items.user_id = users.id
WHERE
  (
    products.brand IN UNNEST(@scope_brands)
  )
GROUP BY
  state
HAVING
  COUNT(DISTINCT order_items.user_id) >= @min_group_size
ORDER BY
  revenue DESC
LIMIT 20
