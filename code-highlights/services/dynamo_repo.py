"""DynamoDB Single-Table repository with strict user isolation."""

import uuid
from decimal import Decimal
import boto3
from boto3.dynamodb.conditions import Key
from services.sm2_engine import Sm2Result, to_decimal_ef, utc_now_iso, utc_today
from shared.config import DEFAULT_EASE_FACTOR, get_region, get_table_name


def get_table():
    """Return the DynamoDB Table resource for MemoraData."""
    dynamodb = boto3.resource("dynamodb", region_name=get_region())
    return dynamodb.Table(get_table_name())


def _user_pk(user_id: str) -> str:
    return f"USER#{user_id}"


def _due_gsi_pk(user_id: str) -> str:
    return f"USER#{user_id}#DUE"


def _query_all(table, **kwargs) -> list:
    """Paginate through all DynamoDB query results transparently."""
    items = []
    response = table.query(**kwargs)
    items.extend(response.get("Items", []))
    while "LastEvaluatedKey" in response:
        response = table.query(ExclusiveStartKey=response["LastEvaluatedKey"], **kwargs)
        items.extend(response.get("Items", []))
    return items


def build_new_card_item(user_id: str, folder_id: str, front_text: str, back_text: str) -> dict:
    """Construct a standardized DynamoDB flashcard item."""
    card_id = str(uuid.uuid4())
    return {
        "PK": _user_pk(user_id),
        "SK": f"CARD#{card_id}",
        "GSI-1PK": _due_gsi_pk(user_id),
        "GSI-1SK": "1970-01-01",
        "FrontText": front_text,
        "BackText": back_text,
        "FolderID": folder_id,
        "Type": "CARD",
        "Repetitions": 0,
        "EaseFactor": Decimal(str(DEFAULT_EASE_FACTOR)),
        "Interval": 0,
        "FailCount": 0,
        "IsLeech": False,
        "TotalReviews": 0,
        "SuccessCount": 0,
        "CreatedAt": utc_now_iso(),
    }


def list_cards(user_id: str, *, due_only: bool = False, folder_id: str | None = None) -> list:
    """List all user cards or strictly due cards via GSI1-DueDate."""
    table = get_table()
    if due_only:
        today_str = utc_today().isoformat()
        items = _query_all(
            table,
            IndexName="GSI1-DueDate",
            KeyConditionExpression=Key("GSI-1PK").eq(_due_gsi_pk(user_id))
            & Key("GSI-1SK").lte(today_str),
        )
        items = [c for c in items if not c.get("IsLeech", False)]
    else:
        items = _query_all(
            table,
            KeyConditionExpression=Key("PK").eq(_user_pk(user_id))
            & Key("SK").begins_with("CARD#"),
        )

    if folder_id:
        items = [c for c in items if c.get("FolderID") == folder_id]
    return items


def get_card(user_id: str, card_sk: str) -> dict | None:
    """Retrieve a single flashcard scoped strictly to the user's partition."""
    table = get_table()
    return table.get_item(Key={"PK": _user_pk(user_id), "SK": card_sk}).get("Item")


def create_cards_batch(user_id: str, folder_id: str, cards_data: list[dict]) -> list[dict]:
    """Persist one or multiple flashcards atomically via DynamoDB batch_writer."""
    table = get_table()
    created_items = [
        build_new_card_item(user_id, folder_id, card["front"], card["back"])
        for card in cards_data
    ]
    with table.batch_writer() as batch:
        for item in created_items:
            batch.put_item(Item=item)
    return created_items


def update_card(
    user_id: str,
    card_sk: str,
    *,
    front_text: str | None = None,
    back_text: str | None = None,
    folder_id: str | None = None,
    reset_leech: bool = False,
) -> dict | None:
    """Update editable fields of a flashcard or reactivate a healed Leech card."""
    existing = get_card(user_id, card_sk)
    if not existing:
        return None

    expr_parts = ["UpdatedAt = :updated_at"]
    attr_names = {}
    attr_values = {":updated_at": utc_now_iso()}

    if front_text is not None:
        expr_parts.append("FrontText = :front")
        attr_values[":front"] = front_text
    if back_text is not None:
        expr_parts.append("BackText = :back")
        attr_values[":back"] = back_text
    if folder_id is not None:
        expr_parts.append("FolderID = :folder")
        attr_values[":folder"] = folder_id
    if reset_leech:
        expr_parts.extend(
            [
                "IsLeech = :leech",
                "FailCount = :fails",
                "Repetitions = :reps",
                "#inv = :interval",
                "#gsi1sk = :due_date",
            ]
        )
        attr_names["#inv"] = "Interval"
        attr_names["#gsi1sk"] = "GSI-1SK"
        attr_values[":leech"] = False
        attr_values[":fails"] = 0
        attr_values[":reps"] = 0
        attr_values[":interval"] = 0
        attr_values[":due_date"] = utc_today().isoformat()

    table = get_table()
    update_kwargs = {
        "Key": {"PK": _user_pk(user_id), "SK": card_sk},
        "UpdateExpression": "SET " + ", ".join(expr_parts),
        "ExpressionAttributeValues": attr_values,
        "ReturnValues": "ALL_NEW",
    }
    if attr_names:
        update_kwargs["ExpressionAttributeNames"] = attr_names

    result = table.update_item(**update_kwargs)
    return result.get("Attributes")


def apply_sm2_update(user_id: str, card_sk: str, sm2: Sm2Result) -> dict:
    """Persist computed SM-2 review parameters onto DynamoDB."""
    table = get_table()
    result = table.update_item(
        Key={"PK": _user_pk(user_id), "SK": card_sk},
        UpdateExpression=(
            "SET Repetitions = :r, EaseFactor = :e, #inv = :i, FailCount = :f, "
            "IsLeech = :l, #gsi1sk = :d, LastReviewedAt = :lr, "
            "TotalReviews = :tr, SuccessCount = :sc"
        ),
        ExpressionAttributeNames={"#inv": "Interval", "#gsi1sk": "GSI-1SK"},
        ExpressionAttributeValues={
            ":r": sm2.repetitions,
            ":e": to_decimal_ef(sm2.ease_factor),
            ":i": sm2.interval,
            ":f": sm2.fail_count,
            ":l": sm2.is_leech,
            ":d": sm2.next_review_date,
            ":lr": sm2.last_reviewed_at,
            ":tr": sm2.total_reviews,
            ":sc": sm2.success_count,
        },
        ReturnValues="ALL_NEW",
    )
    return result.get("Attributes", {})


def delete_card(user_id: str, card_sk: str) -> None:
    """Idempotently delete a single card scoped to the user's partition."""
    table = get_table()
    table.delete_item(Key={"PK": _user_pk(user_id), "SK": card_sk})


def list_folders(user_id: str) -> list:
    """List all folders belonging to the user."""
    table = get_table()
    return _query_all(
        table,
        KeyConditionExpression=Key("PK").eq(_user_pk(user_id))
        & Key("SK").begins_with("FOLDER#"),
    )


def create_folder(user_id: str, name: str, parent_id: str | None = None) -> dict:
    """Create a folder item in the user's partition."""
    folder_id = str(uuid.uuid4())
    folder_item = {
        "PK": _user_pk(user_id),
        "SK": f"FOLDER#{folder_id}",
        "Name": name,
        "ParentID": parent_id,
        "Type": "FOLDER",
        "CreatedAt": utc_now_iso(),
    }
    table = get_table()
    table.put_item(Item=folder_item)
    return folder_item


def delete_folder_cascade(user_id: str, folder_sk: str) -> int:
    """Delete a folder, all descendant subfolders, and their cards safely."""
    table = get_table()
    all_items = _query_all(
        table,
        KeyConditionExpression=Key("PK").eq(_user_pk(user_id)),
    )

    folders = [item for item in all_items if item["SK"].startswith("FOLDER#")]
    cards = [item for item in all_items if item["SK"].startswith("CARD#")]

    folders_to_delete = {folder_sk}
    added_new = True
    while added_new:
        added_new = False
        for folder in folders:
            if folder.get("ParentID") in folders_to_delete and folder["SK"] not in folders_to_delete:
                folders_to_delete.add(folder["SK"])
                added_new = True

    keys_to_delete = [{"PK": _user_pk(user_id), "SK": sk} for sk in folders_to_delete]
    for card in cards:
        if card.get("FolderID") in folders_to_delete:
            keys_to_delete.append({"PK": _user_pk(user_id), "SK": card["SK"]})

    with table.batch_writer() as batch:
        for key in keys_to_delete:
            batch.delete_item(Key=key)

    return len(keys_to_delete)
