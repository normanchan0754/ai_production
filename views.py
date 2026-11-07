from django.shortcuts import render

from django.http import HttpResponse

def index(request):
    return HttpResponse("AI PRODUCTION APP is running!")
