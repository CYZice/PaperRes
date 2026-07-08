from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.models.ingestion_task import IngestionTask
from app.schemas.tasks import TaskStatusResponse

router = APIRouter(prefix="/tasks", tags=["tasks"])


@router.get("/{task_id}", response_model=TaskStatusResponse)
def get_task(task_id: str, db: Annotated[Session, Depends(get_db)]) -> TaskStatusResponse:
    task = db.get(IngestionTask, task_id)
    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found.")

    return TaskStatusResponse(
        task_id=task.task_id,
        paper_id=task.paper_id,
        status=task.status,
        stage=task.stage,
        progress=task.progress,
        error_message=task.error_message,
    )
