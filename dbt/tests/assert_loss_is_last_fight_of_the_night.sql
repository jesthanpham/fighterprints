-- In the one-night tournaments (UFC 1 through UFC 23, the last card with a same-night bracket) a fighter
-- who loses is eliminated, so a loss must be their last fight of that night. A row here means the fight
-- order within the night is wrong. Cards from 2000 on are left out: no fighter has two fights in a night.
select l.fighter_id, l.fight_id, l.event_date
from {{ ref('int_fighter_fight') }} l
join {{ ref('int_fighter_fight') }} later
    on later.fighter_id = l.fighter_id
   and later.event_date = l.event_date
   and later.fight_seq > l.fight_seq
where l.result = 'L'
  and l.event_date < '2000-01-01'
