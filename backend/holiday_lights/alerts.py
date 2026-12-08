"""Owner alerts over SNS email."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from mypy_boto3_sns import SNSClient

logger = logging.getLogger(__name__)

# SNS email subjects must be ASCII, single-line and at most 100 characters.
SUBJECT_MAX_CHARS = 100


class Alerts:
    """Publish plain-text notices to the alert topic.

    Parameters
    ----------
    client : SNSClient
        Shared SNS client, created once at module load.
    topic_arn : str
        The alert topic.
    """

    def __init__(self, client: SNSClient, topic_arn: str) -> None:
        self._client = client
        self._topic_arn = topic_arn

    def publish(self, subject: str, message: str) -> str:
        """Send one notice.

        Parameters
        ----------
        subject : str
            Email subject; non-ASCII characters are replaced and it is cut to 100 characters.
        message : str
            Plain-text body.

        Returns
        -------
        str
            The SNS message ID.

        Raises
        ------
        botocore.exceptions.ClientError
            If SNS refuses the message.
        """
        safe_subject = " ".join(subject.encode("ascii", "replace").decode("ascii").split())
        response = self._client.publish(
            TopicArn=self._topic_arn, Subject=safe_subject[:SUBJECT_MAX_CHARS], Message=message
        )
        message_id = response["MessageId"]
        logger.info("sns.publish topic=%s message_id=%s", self._topic_arn, message_id)
        return message_id
