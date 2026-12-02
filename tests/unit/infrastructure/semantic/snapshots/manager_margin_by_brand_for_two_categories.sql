-- @p0 STRING[] = ('Jeans', 'Sweaters')
-- @scope_brands STRING[] = ("Levi's", 'Wrangler')
SELECT
  products.brand AS brand,
  products.category AS category,
  SUM(
    IF(
      NOT order_items.status IN ('Cancelled', 'Returned'),
      order_items.sale_price - products.cost,
      NULL
    )
  ) AS gross_margin,
  SAFE_DIVIDE(
    (
      SUM(
        IF(
          NOT order_items.status IN ('Cancelled', 'Returned'),
          order_items.sale_price - products.cost,
          NULL
        )
      )
    ),
    (
      SUM(
        IF(NOT order_items.status IN ('Cancelled', 'Returned'), order_items.sale_price, NULL)
      )
    )
  ) AS margin_pct
FROM `bigquery-public-data.thelook_ecommerce.order_items` AS order_items
LEFT JOIN `bigquery-public-data.thelook_ecommerce.products` AS products
  ON order_items.product_id = products.id
WHERE
  (
    products.category IN UNNEST(@p0)
  )
  AND (
    products.brand IN UNNEST(@scope_brands)
  )
GROUP BY
  brand,
  category
ORDER BY
  margin_pct DESC
LIMIT 100
