# -*- coding: utf-8 -*-
"""
@project: UAV_Semantic_Detection_System
@Author: qmm
@file: users/views.py
@date: 2026-08-25
@desc: 用户登录/注册视图
"""

from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_http_methods


@require_http_methods(["GET", "POST"])
def login_view(request):
    """登录页面。"""
    if request.user.is_authenticated:
        return redirect("recognition:home")

    if request.method == "POST":
        username = request.POST.get("username", "").strip()
        password = request.POST.get("password", "")

        if not username or not password:
            return render(request, "users/login.html", {"error": "用户名和密码不能为空"})

        user = authenticate(request, username=username, password=password)
        if user is not None:
            login(request, user)
            next_url = request.GET.get("next", "")
            if next_url and url_has_allowed_host_and_scheme(
                next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
            ):
                return redirect(next_url)
            return redirect("recognition:home")
        else:
            return render(request, "users/login.html", {"error": "用户名或密码错误"})

    return render(request, "users/login.html")


@require_http_methods(["GET", "POST"])
def register_view(request):
    """注册页面。"""
    if request.user.is_authenticated:
        return redirect("recognition:home")

    if request.method == "POST":
        username = request.POST.get("username", "").strip()
        password = request.POST.get("password", "")
        password2 = request.POST.get("password2", "")

        if not username or not password:
            return render(request, "users/register.html", {"error": "用户名和密码不能为空"})

        if password != password2:
            return render(request, "users/register.html", {"error": "两次密码不一致"})

        if User.objects.filter(username=username).exists():
            return render(request, "users/register.html", {"error": "用户名已存在"})

        if len(username) > 150 or not all(c.isalnum() or c in "@.+-_" for c in username):
            return render(request, "users/register.html", {"error": "用户名仅可包含字母、数字和 @ . + - _"})

        try:
            validate_password(password, user=User(username=username))
        except ValidationError as exc:
            return render(request, "users/register.html", {"error": "；".join(exc.messages)})

        user = User.objects.create_user(username=username, password=password)
        login(request, user)
        return redirect("recognition:home")

    return render(request, "users/register.html")


@login_required
@require_http_methods(["GET"])
def logout_view(request):
    """登出。"""
    logout(request)
    return redirect("users:login")


@login_required
@require_http_methods(["GET"])
def whoami(request):
    """返回当前登录用户信息。"""
    return JsonResponse({
        "username": request.user.username,
        "is_authenticated": True,
    })
