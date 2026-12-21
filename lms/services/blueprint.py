"""Master Course Blueprint cloning service (copies structure, preserves canonical Resource pointers)."""

from django.db import transaction

from lms.models import CourseItem, Module, Prerequisite
from lms.services.judge_alias import can_user_link_resource, ensure_judge_alias


@transaction.atomic
def clone_blueprint_to_course(blueprint_course, target_course, *, clear_schedule=True, acting_user=None):
    """Clone Modules, CourseItems, and Prerequisites from a blueprint Course into `target_course`.

    Canonical `Resource` objects are referenced (never duplicated), pinned to each resource's
    `current_version` (or the blueprint's pinned version), and schedules/targets are cleared so
    each Classroom configures its own dates and groups independently.
    When `acting_user` is provided, CSOJ Problem/Contest items the user is not authorized to link
    are skipped so a Blueprint can never be abused to create an unauthorized JudgeAlias.
    """
    target_course.source_blueprint = blueprint_course
    if not target_course.subject_id and blueprint_course.subject_id:
        target_course.subject_id = blueprint_course.subject_id
    if not target_course.grade_level and blueprint_course.grade_level:
        target_course.grade_level = blueprint_course.grade_level
    target_course.save(update_fields=['source_blueprint', 'subject', 'grade_level', 'updated_at'])

    item_map = {}
    existing_max_order = target_course.modules.count()

    for idx, src_mod in enumerate(blueprint_course.modules.prefetch_related('items__resource').order_by('order', 'id')):
        dst_mod = Module.objects.create(
            course=target_course,
            title=src_mod.title,
            description=src_mod.description,
            order=existing_max_order + idx,
            is_visible=src_mod.is_visible,
        )
        for src_item in src_mod.items.all().order_by('order', 'id'):
            if acting_user is not None and src_item.resource.handler_code in ('vnoj_problem', 'vnoj_contest'):
                if not can_user_link_resource(acting_user, src_item.resource):
                    continue
            pinned = src_item.resource.current_version or src_item.pinned_version
            dst_item = CourseItem.objects.create(
                module=dst_mod,
                resource=src_item.resource,
                pinned_version=pinned,
                title_override=src_item.title_override,
                instructions=src_item.instructions,
                order=src_item.order,
                target_scope='all',
                open_at=None if clear_schedule else src_item.open_at,
                due_at=None if clear_schedule else src_item.due_at,
                max_score=src_item.max_score,
                weight=src_item.weight,
                grade_category=src_item.grade_category,
                scoring_mode=src_item.scoring_mode,
                is_visible=src_item.is_visible,
                config=dict(src_item.config or {}),
            )
            if src_item.resource.handler_code in ('vnoj_problem', 'vnoj_contest'):
                ensure_judge_alias(dst_item)
            item_map[src_item.pk] = dst_item

    # Remap Prerequisite edges between cloned CourseItems
    src_prereqs = Prerequisite.objects.filter(course_item_id__in=item_map.keys())
    for sp in src_prereqs:
        dst_item = item_map.get(sp.course_item_id)
        dst_req = item_map.get(sp.required_item_id)
        if dst_item and dst_req:
            Prerequisite.objects.create(
                course_item=dst_item,
                required_item=dst_req,
                rule_type=sp.rule_type,
                threshold=sp.threshold,
            )

    return len(item_map)
