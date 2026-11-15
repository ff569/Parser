PRODUCTS = {
    "vk_groups": {
        "title": "ВК-база сообществ",
        "description": (
            "Сообщества ВКонтакте по вашей нише: название, ссылка, число участников, "
            "описание, контакты, дата последнего поста. Готовый Excel-файл."
        ),
        "price_stars": 150,
        "sla": "10–30 минут",
        "executor": "actions",
        "params_prompt": "Введите нишу для поиска сообществ, например:\nманикюр казань",
        "default_limit": 300,
        "max_limit": 1000,
    },
    "gis_places": {
        "title": "2ГИС: организации",
        "description": (
            "Организации города по рубрике из официального API 2ГИС: название, адрес, "
            "телефоны, сайт, рубрики, координаты. Готовый Excel-файл."
        ),
        "price_stars": 200,
        "sla": "10–30 минут",
        "executor": "actions",
        "params_prompt": "Введите город и рубрику через запятую, например:\nКазань, Стоматологии",
        "default_limit": 400,
        "max_limit": 1000,
    },
    "avito_watch": {
        "title": "Авито: лоты по фильтру",
        "description": (
            "Актуальные лоты Авито по запросу и городу: название, цена, ссылка. "
            "Собирается с жилого IP. Готовый Excel-файл."
        ),
        "price_stars": 300,
        "sla": "до 12 часов",
        "executor": "termux",
        "params_prompt": "Введите город (слаг) и запрос через запятую, например:\nmsk, iphone 13",
        "default_limit": 200,
        "max_limit": 500,
    },
    "wb_niche": {
        "title": "Wildberries: ниша",
        "description": (
            "Товары WB по поисковому запросу: название, бренд, цена, рейтинг, "
            "число отзывов, ссылка. Готовый Excel-файл."
        ),
        "price_stars": 250,
        "sla": "до 12 часов",
        "executor": "termux",
        "params_prompt": "Введите поисковый запрос, например:\nтермокружка",
        "default_limit": 200,
        "max_limit": 500,
    },
}

JOB_TYPES = tuple(PRODUCTS.keys())
