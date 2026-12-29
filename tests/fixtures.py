"""测试用样例：一条带 JOIN / WHERE / ORDER BY / LIMIT 的达梦 SQL 与对应执行计划。"""

SQL = """SELECT *
FROM orders o
LEFT JOIN customers c ON c.customer_id = o.customer_id
WHERE o.status = 'PAID'
  AND o.created_at >= '2026-01-01'
ORDER BY o.created_at DESC
LIMIT 100;"""

PLAN_TEXT = '\n'.join([
    '1   #NSET2: [1, 100, 30]',
    '2     #PRJT2: [1, 100, 30]; exp_num(5), is_atom(FALSE)',
    '3       #TOPN2: [1, 100, 30]; top_num(100), top_off(0)',
    '4         #SORT3: [1, 986, 30]; key_num(1), is_distinct(FALSE)',
    "5           #SLCT2: [1, 986, 30]; ORDERS.STATUS = 'PAID'",
    '6             #CSCN2: [1, 986420, 30]; INDEX33555457(ORDERS)',
])
