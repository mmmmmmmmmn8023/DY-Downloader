# -*- coding: utf-8 -*-
"""DYD 抖音 Web 纯 HTTP 签名包。

A-Bogus / WebSign 实现 vendored 自 Evil0ctal/Douyin_TikTok_Download_API
(Apache-2.0)，原始版权声明与许可见同目录 LICENSE / NOTICE.md。
"""
from .signer import (
    SIGN_USER_AGENT,
    SIGN_IMPERSONATE,
    build_likes_params,
    build_bookmarks_params,
    build_profile_other_params,
    build_posts_params,
    build_detail_params,
    build_digg_params,
    build_collect_params,
    build_collects_params,
    build_collect_videos_params,
    sign_query,
    request_likes,
    request_bookmarks,
    request_collects,
    request_collect_videos,
    request_profile_other,
    request_posts,
    request_detail,
    request_digg,
    request_collect,
)

__all__ = [
    "SIGN_USER_AGENT",
    "SIGN_IMPERSONATE",
    "build_likes_params",
    "build_bookmarks_params",
    "build_profile_other_params",
    "build_posts_params",
    "build_detail_params",
    "build_digg_params",
    "build_collect_params",
    "build_collects_params",
    "build_collect_videos_params",
    "sign_query",
    "request_likes",
    "request_bookmarks",
    "request_collects",
    "request_collect_videos",
    "request_profile_other",
    "request_posts",
    "request_detail",
    "request_digg",
    "request_collect",
]
