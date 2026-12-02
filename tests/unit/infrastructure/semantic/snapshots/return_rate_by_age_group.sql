-- @min_group_size INT64 = 5
SELECT
  CASE
    WHEN users.age < 25
    THEN 'Under 25'
    WHEN users.age < 35
    THEN '25-34'
    WHEN users.age < 45
    THEN '35-44'
    WHEN users.age < 55
    THEN '45-54'
    ELSE '55+'
  END AS age_group,
  SAFE_DIVIDE(
    (
      COUNT(IF(order_items.status = 'Returned', order_items.id, NULL))
    ),
    (
      COUNT(order_items.id)
    )
  ) AS return_rate,
  COUNT(order_items.id) AS total_items
FROM `bigquery-public-data.thelook_ecommerce.order_items` AS order_items
LEFT JOIN `bigquery-public-data.thelook_ecommerce.users` AS users
  ON order_items.user_id = users.id
GROUP BY
  age_group
HAVING
  COUNT(DISTINCT order_items.user_id) >= @min_group_size
ORDER BY
  return_rate DESC
LIMIT 100
