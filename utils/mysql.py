import os


class MySQLOperations:
    """可选的关注联系人查询。

    未提供 DB_FOLLOW_QUERY 或数据库配置时返回空列表，不影响邮件主功能。
    """

    def __init__(self):
        self.connection = None
        self.query = (os.getenv("DB_FOLLOW_QUERY") or "").strip()

    def __enter__(self):
        if not self.query:
            return self

        config = {
            "host": os.getenv("db_host"),
            "port": os.getenv("db_port", "3306"),
            "user": os.getenv("db_user"),
            "password": os.getenv("db_password"),
            "database": os.getenv("db_database"),
            "charset": os.getenv("db_charset", "utf8mb4"),
        }
        missing = [
            name
            for name in ("host", "user", "password", "database")
            if not config[name]
        ]
        if missing:
            raise ValueError("缺少关注人数据库配置: " + ", ".join(missing))

        import pymysql

        self.connection = pymysql.connect(
            host=config["host"],
            port=int(config["port"]),
            user=config["user"],
            password=config["password"],
            database=config["database"],
            charset=config["charset"],
            cursorclass=pymysql.cursors.DictCursor,
        )
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        if self.connection is not None:
            self.connection.close()
        return False

    def select_by_id(self, landid: str):
        if self.connection is None or not self.query:
            return []
        with self.connection.cursor() as cursor:
            cursor.execute(self.query, (landid,))
            return list(cursor.fetchall())
