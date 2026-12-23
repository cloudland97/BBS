"""BongBong News subscriber management — backed by bongnews_subscribers table."""

from utils.db_storage import make_subscriber_crud


(
    add_bongnews_subscriber,
    remove_bongnews_subscriber,
    is_bongnews_subscriber,
    get_bongnews_subscribers,
) = make_subscriber_crud("bongnews_subscribers")
