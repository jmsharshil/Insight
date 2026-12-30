from auth_user.serializers import ChangePasswordSerializer
from rest_framework_simplejwt.authentication import JWTAuthentication
from django.shortcuts import render
from core.pagination import paginate_queryset
from django.db.models import Q

# Create your views here.
from rest_framework.views import APIView
from rest_framework.parsers import MultiPartParser, FormParser
from rest_framework.response import Response
from rest_framework import status
from rest_framework.permissions import IsAuthenticated, AllowAny
from rest_framework.filters import SearchFilter, OrderingFilter
from django_filters.rest_framework import DjangoFilterBackend
from core.utils import apply_filters, get_role_filter_q
from .models import User, Organization, EmailOTP, PasswordSetToken, WebFCMToken
from .serializers import (
    AddUserSerializer,
    RegisterSerializer,
    LoginSerializer,
    VerifyOTPSerializer,
    ForgotPasswordSerializer,
    ResetPasswordSerializer,
    PasswordSetSerializer,
    OrganizationCreateSerializer,
    OrganizationSerializer,
    UserSerializer,
    UserListSerializer,
    UpdateUserSerializer,
    UserProfileSerializer,
    ChangePasswordSerializer
)
from .utils import send_otp_email, send_password_set_email
from django.contrib.auth import authenticate
from rest_framework_simplejwt.tokens import RefreshToken
from leads.models import Lead
from leads.serializers import LeadDetailSerializer
from rest_framework_simplejwt.authentication import JWTAuthentication

ROLES_REQUIRING_LOGIN_OTP_BYPASS = {'student', 'parents'}
RESEND_OTP_COOLDOWN_SECONDS = 30
MAX_OTPS_PER_WINDOW = 5
OTP_WINDOW_MINUTES = 15


def build_login_success_response(user, request):
    """Builds the same response payload the old LoginAPIView returned directly."""
    refresh = RefreshToken.for_user(user)

    profile_pic_url = None
    if user.profile_pic and hasattr(user.profile_pic, 'url'):
        profile_pic_url = request.build_absolute_uri(user.profile_pic.url)

    from students.models import Student, ParentLink
    actual_student_ids = []
    if user.role == 'student':
        student_profile = Student.objects.filter(user=user).first()
        if student_profile:
            actual_student_ids = [str(student_profile.id)]
    elif user.role == 'parents':
        parent_links = ParentLink.objects.filter(parent=user).select_related('student')
        actual_student_ids = [str(pl.student.id) for pl in parent_links if pl.student]

    from auth_user.permissions import get_role_config
    role_config = get_role_config(user.role)
    accessible_modules = getattr(user, 'accessible_modules', None)
    if accessible_modules is None:
        accessible_modules = role_config.get('default_modules', [])
    
    additional_roles = getattr(user, 'additional_roles', None) or []

    return {
        "message": "Login successful",
        "access": str(refresh.access_token),
        "refresh": str(refresh),
        "user": {
            "id": str(user.id),
            "username": user.username,
            "email": user.email,
            "phone": user.phone,
            "name": user.name,
            "role": user.role,
            "role_display": user.get_role_display(),
            "profile_pic": profile_pic_url,
            "organization": str(user.organization.id) if user.organization else None,
            "organization_name": user.organization.name if user.organization else None,
            "linked_students": actual_student_ids,
            "accessible_modules": accessible_modules,
            "additional_roles": additional_roles,
            "canDelete": role_config.get('canDelete', False),
            "canExport": role_config.get('canExport', False),
        }
    }

class RegisterAPIView(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        serializer = RegisterSerializer(data=request.data, context={'request': request})
        if serializer.is_valid():
            user = serializer.save()
            otp = EmailOTP.generate_otp()
            EmailOTP.objects.create(
                user=user,
                otp=otp
            )
            send_otp_email(user, otp)
            return Response({
                "message": "OTP sent to email"
            })
        return Response(
            serializer.errors,
            status=status.HTTP_400_BAD_REQUEST
        )
    

class VerifyOTPAPIView(APIView):
    permission_classes = [AllowAny]

    def post(self, request):

        serializer = VerifyOTPSerializer(data=request.data)

        if serializer.is_valid():
            email = serializer.validated_data['email']
            otp = serializer.validated_data['otp']

            otp_obj = EmailOTP.objects.filter(user__email=email, otp=otp, is_verified=False).last()
            user = User.objects.filter(email=email).first()
            if not user:
                return Response({"error": "User not found"}, status=404)
            
            otp_obj = EmailOTP.objects.filter(user=user,otp=otp,is_verified=False).last()

            if not otp_obj:
                return Response({"error": "Invalid OTP"}, status=400)

            if otp_obj.is_expired():
                return Response({"error": "OTP expired"}, status=400)

            otp_obj.is_verified = True
            otp_obj.save()

            user = otp_obj.user
            user.is_active = True
            user.save()
            return Response({"message": "Account verified successfully"})

        return Response(serializer.errors, status=400)
        
class LoginAPIView(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        serializer = LoginSerializer(data=request.data)
        if serializer.is_valid():
            email = serializer.validated_data['email']
            password = serializer.validated_data['password']
            organization_id = serializer.validated_data.get('organization')
            users = User.objects.filter(email=email)
            if organization_id:
                users = users.filter(organization_id=organization_id)
            user = None
            for candidate in users:
                candidate_user = authenticate(request, username=candidate.username, password=password)
                if candidate_user is not None:
                    user = candidate_user
                    break

            if user is None:
                return Response({
                    "error": "Incorrect email or password"
                }, status=400)
            if not user.is_active:
                return Response({"error": "Account is not verified"}, status=400)

            #for testing:
            return Response(build_login_success_response(user, request)) #for live remove it

            # ── Existing behavior preserved exactly for student/parent ──
            if user.role in ROLES_REQUIRING_LOGIN_OTP_BYPASS:
                return Response(build_login_success_response(user, request))

            # ── Everyone else: require a second OTP step ──
            # Cooldown check
            from django.utils import timezone
            from datetime import timedelta
            last_otp = EmailOTP.objects.filter(user=user).order_by('-created_at').first()
            if last_otp:
                seconds_since = (timezone.now() - last_otp.created_at).total_seconds()
                if seconds_since < RESEND_OTP_COOLDOWN_SECONDS:
                    wait = int(RESEND_OTP_COOLDOWN_SECONDS - seconds_since)
                    return Response(
                        {"error": f"Please wait {wait} seconds before requesting another code."},
                        status=status.HTTP_429_TOO_MANY_REQUESTS,
                    )
            
            # Rate limit check
            recent_otps_count = EmailOTP.objects.filter(
                user=user,
                created_at__gte=timezone.now() - timedelta(minutes=OTP_WINDOW_MINUTES)
            ).count()
            if recent_otps_count >= MAX_OTPS_PER_WINDOW:
                return Response(
                    {"error": f"Maximum OTP requests exceeded. Please try again after {OTP_WINDOW_MINUTES} minutes."},
                    status=status.HTTP_429_TOO_MANY_REQUESTS,
                )

            otp = EmailOTP.generate_otp()
            EmailOTP.objects.create(user=user, otp=otp)
            from .utils import send_login_otp
            send_login_otp(user, otp)

            return Response({
                "otp_required": True,
                "message": "OTP sent to your registered email/WhatsApp. Please verify to complete login.",
                "email": user.email,
                "organization": str(user.organization.id) if user.organization else None,
                "organization_name": user.organization.name if user.organization else None,
            })

        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


class LoginVerifyOTPAPIView(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        serializer = VerifyOTPSerializer(data=request.data)  # just email + otp, already exists
        if serializer.is_valid():
            email = serializer.validated_data['email']
            otp = serializer.validated_data['otp']
            organization_id = request.data.get('organization')

            candidates = User.objects.filter(email=email)
            if organization_id:
                candidates = candidates.filter(organization_id=organization_id)

            otp_obj = EmailOTP.objects.filter(
                user__in=candidates, otp=otp, is_verified=False
            ).order_by('-created_at').first()

            if not otp_obj:
                return Response({"error": "Invalid OTP"}, status=400)
            if otp_obj.is_expired():
                return Response({"error": "OTP expired"}, status=400)

            otp_obj.is_verified = True
            otp_obj.save()

            user = otp_obj.user
            if not user.is_active:
                return Response({"error": "Account is not verified"}, status=400)

            return Response(build_login_success_response(user, request))

        return Response(serializer.errors, status=400)
  
class ResendLoginOTPAPIView(APIView):
    """
    POST /api/auth/login/resend-otp/
 
    Issues a fresh login-verification OTP for a user already mid-login
    (i.e. password already checked, waiting on 2nd factor).
 
    Body: { "email": "...", "organization": "optional-uuid" }
 
    Notes:
      - Does NOT re-check the password. This assumes the frontend only
        shows a "resend code" button on the OTP-entry screen, which is
        only reachable after LoginAPIView already returned otp_required.
      - Old unverified LoginOTP rows are left in place but become dead:
        LoginVerifyOTPAPIView only ever checks the most recent one
        (order_by('-created_at').first()), so a stale code silently
        stops working the moment a new one is issued.
      - A short cooldown prevents spamming the email/WhatsApp send.
    """
    permission_classes = [AllowAny]
 
    def post(self, request):
        email = request.data.get('email')
 
        if not email:
            return Response({"error": "Email is required"}, status=status.HTTP_400_BAD_REQUEST)
 
        candidates = User.objects.filter(email=email)
        
        user = candidates.first()
        if not user:
            return Response({"error": "User not found"}, status=status.HTTP_404_NOT_FOUND)
 
        if not user.is_active:
            return Response({"error": "Account is not verified"}, status=status.HTTP_400_BAD_REQUEST)
 
        if user.role in ROLES_REQUIRING_LOGIN_OTP_BYPASS:
            return Response(
                {"error": "This account does not require OTP verification."},
                status=status.HTTP_400_BAD_REQUEST,
            )
 
        # ── Cooldown: block rapid repeat requests ──
        from django.utils import timezone
        from datetime import timedelta
        last_otp = EmailOTP.objects.filter(user=user).order_by('-created_at').first()
        if last_otp:
            seconds_since = (timezone.now() - last_otp.created_at).total_seconds()
            if seconds_since < RESEND_OTP_COOLDOWN_SECONDS:
                wait = int(RESEND_OTP_COOLDOWN_SECONDS - seconds_since)
                return Response(
                    {"error": f"Please wait {wait} seconds before requesting another code."},
                    status=status.HTTP_429_TOO_MANY_REQUESTS,
                )
 
        # Ensure there is a recent unverified OTP (meaning a recent login was attempted)
        recent_login_otp = EmailOTP.objects.filter(
            user=user, 
            is_verified=False,
            created_at__gte=timezone.now() - timedelta(minutes=10)
        ).exists()
        
        if not recent_login_otp:
            return Response(
                {"error": "No active login session found. Please login again."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Rate limit check
        recent_otps_count = EmailOTP.objects.filter(
            user=user,
            created_at__gte=timezone.now() - timedelta(minutes=OTP_WINDOW_MINUTES)
        ).count()
        if recent_otps_count >= MAX_OTPS_PER_WINDOW:
            return Response(
                {"error": f"Maximum OTP requests exceeded. Please try again after {OTP_WINDOW_MINUTES} minutes."},
                status=status.HTTP_429_TOO_MANY_REQUESTS,
            )

        otp = EmailOTP.generate_otp()
        EmailOTP.objects.create(user=user, otp=otp)
        from .utils import send_login_otp_resend
        send_login_otp_resend(user, otp)
 
        return Response({
            "message": "A new verification code has been sent to your registered email/WhatsApp.",
            "email": user.email,
        })

class OrganizationCreateAPIView(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        serializer = OrganizationCreateSerializer(data=request.data)
        if serializer.is_valid():
            result = serializer.save()
            user = result['user']
            organization = result['organization']
            token = PasswordSetToken.generate_token()
            PasswordSetToken.objects.create(user=user, token=token)
            send_password_set_email(user, token)
            return Response({
                "message": "Organization and super admin user created successfully. Password setup email sent.",
                "organization_id": str(organization.id),
                "user_id": str(user.id),
            }, status=status.HTTP_201_CREATED)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


class AddUserAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        allowed_roles = {'super_admin', 'branch_manager'}
        if request.user.role not in allowed_roles:
            return Response({"error": "You do not have permission to add users."}, status=status.HTTP_403_FORBIDDEN)

        serializer = AddUserSerializer(data=request.data, context={'request': request})
        if serializer.is_valid():
            role = serializer.validated_data.get('role')
            primary_branch = serializer.validated_data.get('branch')
            extra_branches = serializer.validated_data.get('branches', [])

            # branch_manager can only create users for their own branch
            if request.user.role == 'branch_manager':
                manager_branch = request.user.branch
                if not manager_branch:
                    return Response({"error": "Your account is not assigned to a branch."}, status=status.HTTP_403_FORBIDDEN)
                # Force primary branch to manager's branch
                serializer.validated_data['branch'] = manager_branch
                primary_branch = manager_branch

            # Faculty requires at least a primary branch
            if role == 'faculty' and not primary_branch and not extra_branches:
                return Response({"branch": ["Branch is required when creating a faculty user."]}, status=status.HTTP_400_BAD_REQUEST)

            user = serializer.save()
            
            # Automatically create FacultyProfile for faculty users
            if user.role == 'faculty':
                try:
                    from faculty.models import FacultyProfile
                    from faculty.utils import generate_employee_id
                    from django.utils import timezone
                    if not FacultyProfile.objects.filter(user=user).exists():
                        emp_id = generate_employee_id(user.branch)
                        from faculty.utils import generate_faculty_qr_code
                        qr_file = generate_faculty_qr_code(emp_id)
                        fp = FacultyProfile.objects.create(
                            user=user,
                            branch=user.branch,
                            employee_id=emp_id,
                            qualification=user.qualification or 'N/A',
                            specialization=user.specialization or 'N/A',
                            subject_expertise=user.subject_expertise or '',
                            level=user.level or 'cseet',
                            joining_date=user.joining_date or timezone.now().date(),
                            employment_type=user.employment_type,
                            hourly_rate=user.hourly_rate,
                            session_hours=user.session_hours,
                            salary=user.salary,
                            salary_retention_percentage=user.salary_retention_percentage,
                            bank_account=user.bank_account or '',
                            ifsc_code=user.ifsc_code or '',
                            pan_number=user.pan_number or '',
                            work_start_time=user.work_start_time,
                            work_end_time=user.work_end_time,
                        )
                        if qr_file:
                            fp.qr_code.save(qr_file.name, qr_file, save=True)
                        if user.levels.exists():
                            fp.levels.set(user.levels.all())
                except Exception:
                    # If faculty profile fails to create, log it but don't break the user creation
                    pass

            token = PasswordSetToken.generate_token()
            PasswordSetToken.objects.create(user=user, token=token)
            send_password_set_email(user, token)
            return Response({
                "message": "User created successfully. Password setup email sent.",
                "user_id": str(user.id),
                "working_hours": str(user.working_hours),
                "weekly_schedule": user.weekly_schedule,
                "branch": str(user.branch.id) if user.branch else None,
                "branches": [str(b.id) for b in user.branches.all()],
            }, status=status.HTTP_201_CREATED)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


class PasswordSetAPIView(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        data = request.data.copy() if hasattr(request.data, 'copy') else dict(request.data)
        if 'token' not in data and 'token' in request.query_params:
            data['token'] = request.query_params['token']

        serializer = PasswordSetSerializer(data=data)
        if serializer.is_valid():
            token = serializer.validated_data['token']
            password = serializer.validated_data['password']

            token_obj = PasswordSetToken.objects.filter(token=token, is_used=False).last()
            if not token_obj:
                return Response({"error": "Invalid or expired token."}, status=status.HTTP_400_BAD_REQUEST)

            if token_obj.is_expired():
                return Response({"error": "Password set link expired."}, status=status.HTTP_400_BAD_REQUEST)

            token_obj.is_used = True
            token_obj.save()

            user = token_obj.user
            user.set_password(password)
            user.is_active = True
            user.save()
            return Response({"message": "Password set successfully. You may now log in."})

        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)
    

class ForgotPasswordAPIView(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        serializer = ForgotPasswordSerializer(data=request.data)

        if serializer.is_valid():
            email = serializer.validated_data['email']
            user = User.objects.filter(email=email).first()
            if not user:
                return Response({"error": "User not found"}, status=status.HTTP_404_NOT_FOUND)

            if not user.is_active:
                user.is_active = True
                user.save(update_fields=['is_active'])
            
            from django.utils import timezone
            from datetime import timedelta
            
            # Cooldown check
            last_otp = EmailOTP.objects.filter(user=user).order_by('-created_at').first()
            if last_otp:
                seconds_since = (timezone.now() - last_otp.created_at).total_seconds()
                if seconds_since < RESEND_OTP_COOLDOWN_SECONDS:
                    wait = int(RESEND_OTP_COOLDOWN_SECONDS - seconds_since)
                    return Response(
                        {"error": f"Please wait {wait} seconds before requesting another code."},
                        status=status.HTTP_429_TOO_MANY_REQUESTS,
                    )
            
            # Rate limit check
            recent_otps_count = EmailOTP.objects.filter(
                user=user,
                created_at__gte=timezone.now() - timedelta(minutes=OTP_WINDOW_MINUTES)
            ).count()
            if recent_otps_count >= MAX_OTPS_PER_WINDOW:
                return Response(
                    {"error": f"Maximum OTP requests exceeded. Please try again after {OTP_WINDOW_MINUTES} minutes."},
                    status=status.HTTP_429_TOO_MANY_REQUESTS,
                )
            
            otp = EmailOTP.generate_otp()
            EmailOTP.objects.create(user=user,otp=otp)
            send_otp_email(user, otp)
            return Response({"message": "OTP sent successfully"})

        return Response(
            serializer.errors,
            status=status.HTTP_400_BAD_REQUEST
        )
    
class ResetPasswordAPIView(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        serializer = ResetPasswordSerializer(data=request.data)

        if serializer.is_valid():
            email = serializer.validated_data['email']
            otp = serializer.validated_data['otp']
            password = serializer.validated_data['password']

            otp_obj = EmailOTP.objects.filter(user__email=email, otp=otp, is_verified=False).last()
            if not otp_obj:
                return Response({"error": "Invalid OTP"}, status=status.HTTP_400_BAD_REQUEST)

            if otp_obj.is_expired():
                return Response({"error": "OTP expired"}, status=status.HTTP_400_BAD_REQUEST)

            otp_obj.is_verified = True
            otp_obj.save()

            user = otp_obj.user
            user.set_password(password)
            user.save()

            return Response({"message": "Password reset successful"})

        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


class ChangePasswordAPIView(APIView):
    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated]

    def post(self, request):
        serializer = ChangePasswordSerializer(data=request.data)

        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        user = request.user
        current_password = serializer.validated_data['current_password']
        new_password = serializer.validated_data['new_password']

        if not user.check_password(current_password):
            return Response(
                {"current_password": "Current password is incorrect"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        user.set_password(new_password)
        user.save(update_fields=['password'])

        return Response({"message": "Password changed successfully"}, status=status.HTTP_200_OK)

class ParentStudentProfileAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        parent_user = request.user

        if parent_user.role != 'parents':
            return Response(
                {"success": False, "message": "Only parent users can access this endpoint."},
                status=status.HTTP_403_FORBIDDEN,
            )

        # Prefer ParentLink as source of truth (per updated architecture)
        from students.models import ParentLink, Student
        from leads.models import Lead
        from leads.serializers import LeadDetailSerializer
        parent_link = ParentLink.objects.select_related('student', 'student__user').filter(
            parent=parent_user, is_primary=True
        ).first()
        if not parent_link:
            parent_link = ParentLink.objects.select_related('student', 'student__user').filter(
                parent=parent_user
            ).first()
        
        if not parent_link:
            # Fallback to M2M
            student_user = parent_user.linked_students.first()
            if not student_user:
                return Response(
                    {"success": False, "message": "No student is linked to this parent account."},
                    status=status.HTTP_404_NOT_FOUND,
                )
            try:
                student = Student.objects.get(user=student_user)
            except Student.DoesNotExist:
                student = None
        else:
            student = parent_link.student
            student_user = student.user if student else None

        if not student:
            return Response(
                {"success": False, "message": "Linked student profile not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        from leads.models import Lead
        lead = Lead.objects.filter(email__iexact=student.email).order_by('-created_at').first()
        if not lead:
            lead = Lead.objects.filter(phone_student=student.phone_student).order_by('-created_at').first()

        student_data = {
            "id": str(student.id),
            "admission_number": student.admission_number,
            "username": getattr(student_user, 'username', ''),
            "email": student.email,
            "phone": student.phone_student,
            "name": student.full_name,
            "role": "student",
            "batch": student.current_batch_name,
            "photo": request.build_absolute_uri(student.photo.url) if student.photo else None,
        }

        return Response(
            {
                "success": True,
                "data": {
                    "parent": {
                        "id": str(parent_user.id),
                        "email": parent_user.email,
                        "name": parent_user.name,
                        "relationship": parent_link.relationship if parent_link else "parent",
                    },
                    "student": student_data,
                    "student_lead_profile": LeadDetailSerializer(lead).data if lead else None,
                },
            },
            status=status.HTTP_200_OK,
        )
    

from django.shortcuts import get_object_or_404

class UpdateUserAPIView(APIView):
    permission_classes = [IsAuthenticated]
    parser_classes = [MultiPartParser, FormParser]

    def get_user(self, request, user_id):
        return get_object_or_404(User, id=user_id, organization=request.user.organization)

    def get(self, request, user_id):
        user = self.get_user(request, user_id)
        serializer = UserSerializer(user, context={'request': request})
        return Response(serializer.data)

    def put(self, request, user_id):
        user = self.get_user(request, user_id)

        serializer = UpdateUserSerializer(
            user,
            data=request.data,
            context={'request': request}
        )

        if serializer.is_valid():
            serializer.save()
            return Response({
                "success": True,
                "message": "User updated successfully",
                "data": serializer.data
            })

        return Response(serializer.errors, status=400)

    def patch(self, request, user_id):
        user = self.get_user(request, user_id)

        serializer = UpdateUserSerializer(
            user,
            data=request.data,
            partial=True,
            context={'request': request}
        )

        if serializer.is_valid():
            serializer.save()
            return Response({
                "success": True,
                "message": "User updated successfully",
                "data": serializer.data
            })

        return Response(serializer.errors, status=400)
    
class DeleteUserAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def delete(self, request, user_id):
        user = get_object_or_404(User, id=user_id, organization=request.user.organization)

        user.is_active = False
        user.save(update_fields=['is_active'])

        return Response({
            "success": True,
            "message": "User deactivated successfully"
        })

class UserListAPIView(APIView):
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_fields = ['is_active', 'branch', 'organization']
    search_fields = ['name', 'email', 'phone']
    ordering_fields = '__all__'
    pagination_class = None

    def get(self, request):
        _prefetch = ('branches', 'levels', 'levels__course', 'faculty_chapters__subject')
        if request.user.is_superuser:
            users = User.objects.select_related('branch').prefetch_related(*_prefetch).all().order_by('-created_at')
        elif request.user.role == 'super_admin':
            users = User.objects.select_related('branch').prefetch_related(*_prefetch).filter(
                Q(organization=request.user.organization) | Q(is_superuser=True)
            ).order_by('-created_at')
        else:
            users = User.objects.select_related('branch').prefetch_related(*_prefetch).filter(organization=request.user.organization).order_by('-created_at')
        roles = self.request.query_params.getlist('role') or self.request.query_params.getlist('roles')
        is_active = self.request.query_params.get('is_active')
        branch = self.request.query_params.get('branch')  # explicit support for branch param

        if roles:
            # Handle comma-separated list if passed as ?role=admin,student
            if len(roles) == 1 and ',' in roles[0]:
                roles = [r.strip() for r in roles[0].split(',')]
            users = users.filter(get_role_filter_q(roles))
            
        if is_active is not None:  # support ?is_active=true/false or 1/0
            users = users.filter(is_active=is_active.lower() in ('true', '1', 'yes') if isinstance(is_active, str) else bool(is_active))
        
        if branch:
            # Match users whose primary branch OR any assigned multi-branch matches
            users = users.filter(
                Q(branch_id=branch) | Q(branches=branch)
            ).distinct()

        level_id = self.request.query_params.get('level_id')
        level_param = self.request.query_params.get('level')
        if level_id:
            users = users.filter(levels__id=level_id).distinct()
        elif level_param:
            users = users.filter(
                Q(level__iexact=level_param) |
                Q(levels__name__icontains=level_param) |
                Q(levels__course__course_type__iexact=level_param)
            ).distinct()

        users = apply_filters(self, request, users)
        serializer = UserListSerializer(users, many=True)
        return Response({
            'success': True,
            'data': serializer.data
        }, status=status.HTTP_200_OK)

class UserProfileAPIView(APIView):
    parser_classes = [MultiPartParser, FormParser]
    def get(self, request):
        """
        Get details of the currently authenticated user.
        """
        serializer = UserProfileSerializer(request.user, context={'request': request})
        return Response(serializer.data, status=status.HTTP_200_OK)
    
    def put(self, request):
        """
        Update name and email for the currently authenticated user.
        """
        user = request.user
        serializer = UserProfileSerializer(user, data=request.data, partial=True, context={'request': request}) # Use partial=True to allow partial updates
        if serializer.is_valid():
            serializer.save()
            return Response({
                "success": True,
                "message": "Profile updated successfully",
                "data": serializer.data
            }, status=status.HTTP_200_OK)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

class OrganizationDetailAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        if not request.user.organization:
            return Response({"error": "User does not belong to an organization."}, status=status.HTTP_404_NOT_FOUND)
        
        serializer = OrganizationSerializer(request.user.organization)
        return Response({
            "success": True,
            "data": serializer.data
        })

    def patch(self, request):
        if not request.user.organization:
            return Response({"error": "User does not belong to an organization."}, status=status.HTTP_404_NOT_FOUND)
        
        # Optionally, restrict this to super_admin or admin roles
        if request.user.role != 'super_admin':
            return Response({"error": "You do not have permission to update organization details."}, status=status.HTTP_403_FORBIDDEN)

        serializer = OrganizationSerializer(request.user.organization, data=request.data, partial=True)
        if serializer.is_valid():
            serializer.save()
            return Response({
                "success": True,
                "message": "Organization updated successfully",
                "data": serializer.data
            })
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


class RegisterFCMTokenView(APIView):
    """
    POST /api/auth/fcm-token/

    Register or update the device FCM push notification token for the
    currently authenticated user.

    Request body:
        { "fcm_token": "<device_token_from_firebase>" }

    The mobile app should call this endpoint:
      - After the user logs in
      - When Firebase issues a new token (onTokenRefresh)
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        """
        GET /api/auth/fcm-token/
        Return the currently registered FCM token for the user.
        """
        fcm_token = getattr(request.user, 'fcm_token', '')
        return Response({
            "success": True,
            "data": {
                "fcm_token": fcm_token,
                "is_registered": bool(fcm_token)
            }
        }, status=status.HTTP_200_OK)

    def post(self, request):
        fcm_token = request.data.get("fcm_token", "").strip()
        if not fcm_token:
            return Response(
                {"detail": "'fcm_token' is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Bug fix: clear this token from other users to prevent cross-user notifications on shared devices.
        from django.contrib.auth import get_user_model
        User = get_user_model()
        User.objects.filter(fcm_token=fcm_token).exclude(id=request.user.id).update(fcm_token="")

        request.user.fcm_token = fcm_token
        request.user.save(update_fields=["fcm_token"])

        return Response({"detail": "FCM token registered successfully."}, status=status.HTTP_200_OK)

    def delete(self, request):
        """
        DELETE /api/auth/fcm-token/
        Clear the FCM token (e.g. on logout so no notifications are sent).
        """
        request.user.fcm_token = ""
        request.user.save(update_fields=["fcm_token"])
        return Response({"detail": "FCM token cleared."}, status=status.HTTP_200_OK)


def _extract_web_fcm_token(request) -> str:
    """Read browser FCM token from JSON body or query params (`token` or `fcm_token`)."""
    raw = (
        request.data.get("token")
        or request.data.get("fcm_token")
        or request.query_params.get("token")
        or request.query_params.get("fcm_token")
        or ""
    )
    return str(raw).strip()


def _unregister_web_fcm_tokens_for_request(request):
    """Shared handler for DELETE /api/auth/fcm-token/web/ and POST /api/auth/fcm-token/web/unregister/."""
    token = _extract_web_fcm_token(request)
    raw_all = request.data.get("all")
    if raw_all is None:
        raw_all = request.query_params.get("all")
    remove_all = str(raw_all).strip().lower() in ("true", "1", "yes") if raw_all is not None else False

    if remove_all:
        deleted_count, _ = WebFCMToken.objects.filter(user=request.user).delete()
        return Response({
            "success": True,
            "detail": "All web FCM tokens unregistered successfully.",
            "removed_count": deleted_count,
        }, status=status.HTTP_200_OK)

    if not token:
        return Response(
            {"success": False, "detail": "'token' (or 'fcm_token') is required, or pass all=true."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    deleted_count, _ = WebFCMToken.objects.filter(user=request.user, token=token).delete()
    return Response({
        "success": True,
        "detail": "Web FCM token unregistered successfully.",
        "removed_count": deleted_count,
    }, status=status.HTTP_200_OK)


class RegisterWebFCMTokenView(APIView):
    """
    GET    /api/auth/fcm-token/web/  — List active browser FCM tokens for the current user
    POST   /api/auth/fcm-token/web/  — Register or refresh a browser FCM web push token
    DELETE /api/auth/fcm-token/web/  — Unregister a browser FCM token (body or ?token=..., or all=true)

    Kept separate from /api/auth/fcm-token/ (mobile) so desktop browsers never overwrite
    a user's mobile FCM token and multiple browsers can be registered simultaneously.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        tokens = WebFCMToken.objects.filter(user=request.user, is_active=True)
        data = [
            {
                "id": str(obj.id),
                "token": obj.token,
                "browser": obj.browser,
                "device_name": obj.device_name,
                "is_active": obj.is_active,
                "created_at": obj.created_at,
                "updated_at": obj.updated_at,
                "last_used_at": obj.last_used_at,
            }
            for obj in tokens
        ]
        return Response({
            "success": True,
            "count": len(data),
            "is_registered": len(data) > 0,
            "data": data,
        }, status=status.HTTP_200_OK)

    def post(self, request):
        token = _extract_web_fcm_token(request)
        if not token:
            return Response(
                {"success": False, "detail": "'token' (or 'fcm_token') is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if len(token) > 512:
            return Response(
                {"success": False, "detail": "FCM token exceeds maximum allowed length (512 characters)."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        browser = str(request.data.get("browser") or "").strip()[:100]
        device_name = str(request.data.get("device_name") or "").strip()[:255]
        user_agent = str(
            request.data.get("user_agent") or request.META.get("HTTP_USER_AGENT", "")
        ).strip()

        # Reassigning the unique token to request.user prevents cross-user push leaks
        # when multiple staff/students sign into the portal on a shared desktop browser.
        obj, created = WebFCMToken.objects.update_or_create(
            token=token,
            defaults={
                "user": request.user,
                "browser": browser,
                "device_name": device_name,
                "user_agent": user_agent,
                "is_active": True,
            },
        )

        return Response({
            "success": True,
            "detail": "Web FCM token registered successfully.",
            "created": created,
            "data": {
                "id": str(obj.id),
                "token": obj.token,
                "browser": obj.browser,
                "device_name": obj.device_name,
                "is_active": obj.is_active,
                "updated_at": obj.updated_at,
            },
        }, status=status.HTTP_200_OK)

    def delete(self, request):
        return _unregister_web_fcm_tokens_for_request(request)


class UnregisterWebFCMTokenView(APIView):
    """
    POST /api/auth/fcm-token/web/unregister/

    Convenience POST endpoint for unregistering a browser FCM token (useful on logout
    when proxies or HTTP clients strip bodies on DELETE requests).
    """
    permission_classes = [IsAuthenticated]

    def post(self, request):
        return _unregister_web_fcm_tokens_for_request(request)


class LogoutAPIView(APIView):
    """
    POST /api/auth/logout/

    Unified logout endpoint for both Web (desktop/laptop browsers) and Mobile apps.
    Stops push notifications for the logged-out device without affecting other devices.

    Optional JSON body:
      - Web logout (recommended):
          { "token": "<browser_fcm_token>" }   (or "web_fcm_token")
        Removes ONLY that browser's WebFCMToken. Mobile `User.fcm_token` and other
        browsers remain untouched.
      - Web logout without token (empty body `{}`):
        Removes WebFCMToken records matching this browser's User-Agent (or all of the
        user's web tokens if no User-Agent match exists). Never clears mobile `User.fcm_token`.
      - Clear all browsers:
          { "all_web": true }
      - Mobile logout:
          { "platform": "mobile" }  or  { "clear_mobile": true }  or  { "fcm_token": "<mobile_token>" }
        Clears `User.fcm_token` without touching desktop `WebFCMToken` records.
      - Optional JWT refresh token:
          { "refresh": "<refresh_token>" }
        Blacklisted if SimpleJWT token_blacklist is enabled.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request):
        user = request.user
        platform = str(request.data.get("platform") or "").strip().lower()
        web_token = str(
            request.data.get("web_fcm_token")
            or request.data.get("token")
            or ""
        ).strip()
        fcm_token = str(request.data.get("fcm_token") or "").strip()

        raw_all_web = request.data.get("all_web")
        all_web = str(raw_all_web).strip().lower() in ("true", "1", "yes") if raw_all_web is not None else False
        explicit_no_all_web = raw_all_web is not None and not all_web

        raw_clear_mobile = request.data.get("clear_mobile")
        clear_mobile = str(raw_clear_mobile).strip().lower() in ("true", "1", "yes") if raw_clear_mobile is not None else False

        web_tokens_removed = 0
        mobile_token_cleared = False

        # 1. Handle explicit mobile logout
        if platform == "mobile" or clear_mobile:
            current_mobile = (getattr(user, "fcm_token", "") or "").strip()
            if current_mobile and (not fcm_token or current_mobile == fcm_token):
                user.fcm_token = ""
                user.save(update_fields=["fcm_token"])
                mobile_token_cleared = True
        elif fcm_token:
            # Auto-detect whether `fcm_token` belongs to WebFCMToken or mobile User.fcm_token
            deleted_web, _ = WebFCMToken.objects.filter(user=user, token=fcm_token).delete()
            if deleted_web:
                web_tokens_removed += deleted_web
            elif (getattr(user, "fcm_token", "") or "").strip() == fcm_token:
                user.fcm_token = ""
                user.save(update_fields=["fcm_token"])
                mobile_token_cleared = True

        # 2. Handle web browser token cleanup
        if all_web:
            deleted_web, _ = WebFCMToken.objects.filter(user=user).delete()
            web_tokens_removed += deleted_web
        elif web_token:
            deleted_web, _ = WebFCMToken.objects.filter(user=user, token=web_token).delete()
            web_tokens_removed += deleted_web
        elif platform != "mobile" and not clear_mobile and not fcm_token and not explicit_no_all_web:
            # Fallback when web client calls POST /api/auth/logout/ with an empty body `{}`:
            # prefer removing tokens matching this browser's User-Agent; if none match, clear
            # all web tokens for this user so logged-out browsers stop receiving notifications.
            ua = str(request.META.get("HTTP_USER_AGENT", "") or "").strip()
            if ua:
                deleted_web, _ = WebFCMToken.objects.filter(user=user, user_agent=ua).delete()
                web_tokens_removed += deleted_web
            if web_tokens_removed == 0:
                deleted_web, _ = WebFCMToken.objects.filter(user=user).delete()
                web_tokens_removed += deleted_web

        # 3. Best-effort refresh token blacklist (only active if token_blacklist app is installed)
        refresh_token = str(request.data.get("refresh") or "").strip()
        if refresh_token:
            try:
                token_obj = RefreshToken(refresh_token)
                if hasattr(token_obj, "blacklist"):
                    token_obj.blacklist()
            except Exception:
                pass

        return Response({
            "success": True,
            "message": "Logged out successfully.",
            "web_tokens_removed": web_tokens_removed,
            "mobile_token_cleared": mobile_token_cleared,
        }, status=status.HTTP_200_OK)

class ToggleUserStatusAPIView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, user_id):
        user = get_object_or_404(User, id=user_id, organization=request.user.organization)
        is_active = request.data.get('is_active')
        
        if is_active is None:
            return Response(
                {"success": False, "message": "is_active field is required."},
                status=status.HTTP_400_BAD_REQUEST
            )
            
        if not isinstance(is_active, bool):
            return Response(
                {"success": False, "message": "is_active must be a boolean value."},
                status=status.HTTP_400_BAD_REQUEST
            )
            
        user.is_active = is_active
        user.save(update_fields=['is_active'])
        
        action_str = "activated" if is_active else "deactivated"
        return Response({
            "success": True,
            "message": f"User {action_str} successfully",
            "data": {
                "user_id": str(user.id),
                "is_active": user.is_active
            }
        }, status=status.HTTP_200_OK)


class TestNotificationAPIView(APIView):
    """
    POST /api/auth/test-notification/
    
    Trigger a manual push notification for testing.
    Payload:
    {
      "title": "Test Title",
      "body": "Test Message",
      "user_id": "optional-uuid" // defaults to self
    }
    """
    permission_classes = [IsAuthenticated]

    def post(self, request):
        title = request.data.get("title", "Test Notification")
        body = request.data.get("body", "This is a test message from the API!")
        user_id = request.data.get("user_id")
        manual_token = request.data.get("fcm_token")
        
        target_email = "manual token"
        target_user_id = None

        if manual_token:
            actual_token = manual_token
            include_web_tokens = False
            if user_id:
                try:
                    target_user = User.objects.get(id=user_id)
                    target_email = target_user.email
                    target_user_id = target_user.id
                except User.DoesNotExist:
                    pass
        else:
            include_web_tokens = True
            if user_id:
                target_user = get_object_or_404(User, id=user_id)
            else:
                target_user = request.user
                
            # Ensure we have the absolute latest data from DB
            target_user.refresh_from_db()
            target_email = target_user.email
            target_user_id = target_user.id

            actual_token = (getattr(target_user, 'fcm_token', '') or '').strip()
            has_web_tokens = WebFCMToken.objects.filter(user=target_user, is_active=True).exists()
            if not actual_token and not has_web_tokens:
                return Response(
                    {"success": False, "message": f"User {target_email} does not have an FCM token (mobile or web) registered."},
                    status=status.HTTP_400_BAD_REQUEST
                )

        print(f"\n[{'='*50}]")
        print(f"DEBUG: Triggering Test Notification")
        print(f"DEBUG: Target Email: {target_email}")
        print(f"DEBUG: Using Mobile/Manual Token: {actual_token[:40]}... (length: {len(actual_token)})")
        
        # Import the helper we already have
        from chat.notifications import send_fcm_notification
        
        fcm_response = send_fcm_notification(
            token=actual_token,
            title=title,
            body=body,
            data={"type": "test_notification"},
            user_id=target_user_id,
            include_web_tokens=include_web_tokens,
        )

        print(f"DEBUG: Final FCM Response: {fcm_response}")
        print(f"[{'='*50}]\n")

        return Response({
            "success": True, 
            "message": f"Push notification triggered for {target_email}.",
            "fcm_response": fcm_response
        }, status=status.HTTP_200_OK)


from .serializers import NotificationHistorySerializer
from .models import NotificationHistory
from core.pagination import paginate_queryset

from django.utils import timezone
from datetime import timedelta

class NotificationHistoryAPIView(APIView):
    """
    GET /api/auth/notifications/
    Fetch notification history for the authenticated user.
    Automatically deletes history older than 60 days.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        # ── 60-Day Retention Policy: Delete older records first ──
        cutoff_date = timezone.now() - timedelta(days=60)
        NotificationHistory.objects.filter(user=request.user, created_at__lt=cutoff_date).delete()

        # ── Fetch the remaining valid history ──
        from chat.notifications import filter_notifications_for_user
        base_qs = filter_notifications_for_user(
            NotificationHistory.objects.filter(user=request.user),
            request.user,
        )
        qs = base_qs
        notification_type = request.query_params.get('type') or request.query_params.get('notification_type')
        if notification_type in ('reimbursement', 'reimbursements'):
            qs = qs.filter(
                Q(notification_type='payroll', data__has_key='reimbursement_id') |
                Q(notification_type=notification_type)
            )
        elif notification_type in ('sales', 'odometer'):
            qs = qs.filter(
                Q(notification_type='sales') |
                Q(data__has_key='odometer_reading_id') |
                Q(data__has_key='sales_activity_id')
            )
        elif notification_type in ('inventory', 'item_allocation'):
            qs = qs.filter(
                Q(notification_type='inventory') |
                Q(data__has_key='allocation_id')
            )
        elif notification_type:
            qs = qs.filter(notification_type=notification_type)

        action_required_param = request.query_params.get('action_required')
        if action_required_param is not None and str(action_required_param).strip() != '':
            val = str(action_required_param).strip().lower()
            if val in ('true', '1', 'yes'):
                qs = qs.filter(action_required=True)
            elif val in ('false', '0', 'no'):
                qs = qs.filter(action_required=False)

        action_status_param = request.query_params.get('action_status')
        if action_status_param:
            qs = qs.filter(action_status=str(action_status_param).strip().lower())

        is_read_param = request.query_params.get('is_read')
        if is_read_param is not None and str(is_read_param).strip() != '':
            val = str(is_read_param).strip().lower()
            if val in ('true', '1', 'yes'):
                qs = qs.filter(is_read=True)
            elif val in ('false', '0', 'no'):
                qs = qs.filter(is_read=False)

        response = paginate_queryset(qs, request, NotificationHistorySerializer)
        response.data['action_required_count'] = base_qs.filter(action_required=True).count()
        return response

    def patch(self, request):
        """
        PATCH /api/auth/notifications/
        Mark all unread notifications as read.
        """
        from chat.notifications import filter_notifications_for_user
        qs = filter_notifications_for_user(
            NotificationHistory.objects.filter(user=request.user, is_read=False),
            request.user,
        )
        updated = qs.update(is_read=True)
        return Response({
            "success": True,
            "message": f"Marked {updated} notifications as read."
        }, status=status.HTTP_200_OK)

class PopupNotificationAPIView(APIView):
    """
    GET /api/auth/notifications/popup/
    Returns the latest unread notifications to show as a popup on app open.
    Does NOT mark them as read — that happens explicitly via POST when the
    popup is dismissed, so a crash/early-close doesn't silently lose them.

    Query params:
        limit (optional, default 5) — max notifications to return.

    POST /api/auth/notifications/popup/
    Marks the given notification(s) as read (called when the popup is closed).
    Body: { "ids": ["uuid1", "uuid2", ...] }
    If "ids" is omitted, marks ALL currently unread notifications as read.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        # try:
        #     limit = int(request.query_params.get('limit', 5))
        # except (TypeError, ValueError):
        #     limit = 5
        # limit = max(1, min(limit, 50))  # sane bounds

        from chat.notifications import filter_notifications_for_user
        base_user_qs = filter_notifications_for_user(
            NotificationHistory.objects.filter(user=request.user),
            request.user,
        )
        unread_qs = base_user_qs.filter(is_read=False)
        action_required_param = request.query_params.get('action_required')
        if action_required_param is not None and str(action_required_param).strip() != '':
            val = str(action_required_param).strip().lower()
            if val in ('true', '1', 'yes'):
                unread_qs = unread_qs.filter(action_required=True)
            elif val in ('false', '0', 'no'):
                unread_qs = unread_qs.filter(action_required=False)

        total_unread = unread_qs.count()
        action_required_count = base_user_qs.filter(action_required=True).count()
        # notifications = list(unread_qs.order_by('-created_at')[:limit])
        notifications = list(unread_qs.order_by('-created_at'))

        serializer = NotificationHistorySerializer(notifications, many=True)
        return Response({
            "success": True,
            "total_unread": total_unread,
            "action_required_count": action_required_count,
            "data": serializer.data,
        }, status=status.HTTP_200_OK)

    def post(self, request):
        ids = request.data.get('ids')

        from chat.notifications import filter_notifications_for_user
        qs = filter_notifications_for_user(
            NotificationHistory.objects.filter(user=request.user, is_read=False),
            request.user,
        )
        if ids:
            qs = qs.filter(id__in=ids)

        updated = qs.update(is_read=True)
        return Response({
            "success": True,
            "message": f"Marked {updated} notification(s) as read.",
        }, status=status.HTTP_200_OK)