-- A name is unresolved exactly when it has no fighter_id: every other method must name a fighter.
select *
from {{ ref('stg_fighter_identity') }}
where (fighter_id is null) <> (method = 'unresolved')
