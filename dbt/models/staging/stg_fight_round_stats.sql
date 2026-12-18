{{ config(materialized='table', post_hook='analyze {{ this }}') }}
-- One row per fighter per round. Stats are keyed by (event name, bout) only, so map them to a fight_id
-- through every listing in fight_details (a fight can be listed under two event names), then attach
-- the resolved fighter_id.
-- Exception: a bout fought twice on one card (Sakuraba vs Silveira at UFC Ultimate Japan) is listed twice
-- under the same event and bout. Fight details, fight results and fight stats all list the card in the
-- same order, so the nth listing of the bout gets the nth block of stat rows (a block starts at a
-- fighter's Round 1).
with listings as (
    select
        event_name,
        bout,
        fight_id,
        row_number() over (partition by event_name, bout order by first_row) as occurrence,
        count(*) over (partition by event_name, bout)                       as listed_times
    from (
        select
            {{ clean('event') }}         as event_name,
            {{ clean('bout') }}          as bout,
            {{ id_from_url('url') }}     as fight_id,
            min(_row_num)                as first_row
        from {{ source('src', 'ufc_fight_details') }}
        group by 1, 2, 3
    ) d
),

stat_rows as (
    select
        s.*,
        {{ clean('s.event') }}  as event_key,
        {{ clean('s.bout') }}   as bout_key,
        replace({{ clean('s.round') }}, 'Round ', '')::int as round_num,
        {{ clean('s.fighter') }} as fighter_name
    from {{ source('src', 'ufc_fight_stats') }} s
    where {{ clean('s.round') }} is not null and {{ clean('s.fighter') }} is not null
),

blocks as (
    select
        *,
        greatest(
            sum(case when round_num = 1 then 1 else 0 end)
                over (partition by event_key, bout_key, fighter_name order by _row_num),
            1
        ) as block
    from stat_rows
),

rows as (
    select
        l.fight_id,
        b.*
    from blocks b
    join listings l
        on l.event_name = b.event_key
       and l.bout = b.bout_key
       and (l.listed_times = 1 or l.occurrence = least(b.block, l.listed_times))
),

deduped as (
    select *, row_number() over (partition by fight_id, round_num, fighter_name order by _row_num) as dup_rank
    from rows
)

select
    d.fight_id,
    d.round_num,
    d.fighter_name,
    i.fighter_id,
    {{ to_int('d.kd') }}        as kd,
    {{ of_landed('d.sig_str') }}    as sig_landed,
    {{ of_attempted('d.sig_str') }} as sig_att,
    {{ of_landed('d.total_str') }}  as total_landed,
    {{ of_attempted('d.total_str') }} as total_att,
    {{ of_landed('d.td') }}         as td_landed,
    {{ of_attempted('d.td') }}      as td_att,
    {{ to_int('d.sub_att') }}   as sub_att,
    {{ to_int('d.rev') }}       as rev,
    {{ mmss_to_seconds('d.ctrl') }} as ctrl_s,
    {{ of_landed('d.head') }}       as head_landed,
    {{ of_attempted('d.head') }}    as head_att,
    {{ of_landed('d.body') }}       as body_landed,
    {{ of_attempted('d.body') }}    as body_att,
    {{ of_landed('d.leg') }}        as leg_landed,
    {{ of_attempted('d.leg') }}     as leg_att,
    {{ of_landed('d.distance') }}   as distance_landed,
    {{ of_landed('d.clinch') }}     as clinch_landed,
    {{ of_landed('d.ground') }}     as ground_landed
from deduped d
left join {{ ref('stg_fighter_identity') }} i
    on i.fight_id = d.fight_id and i.name_as_written = d.fighter_name
where d.dup_rank = 1
