import { SignIn } from "@clerk/nextjs";

export default async function SignInPage({
  searchParams,
}: {
  searchParams: Promise<{ redirect_url?: string }>;
}) {
  const invited = (await searchParams).redirect_url === "/invitations/accept";
  return (
    <SignIn
      path="/sign-in"
      routing="path"
      signUpUrl="/sign-up"
      forceRedirectUrl={invited ? "/invitations/accept" : "/dashboard"}
      signUpForceRedirectUrl={invited ? "/invitations/accept" : "/dashboard"}
    />
  );
}
