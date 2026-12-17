{% test unique_combination(model, columns) %}
-- A model's grain: no two rows share these columns. Catches a join that fans out.
select {{ columns | join(', ') }}, count(*) as n
from {{ model }}
group by {{ columns | join(', ') }}
having count(*) > 1
{% endtest %}
